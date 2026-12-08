/*
 * J613 (MacBook Air M3) device glue for the AVHD virtual HID page that m1n1
 * exposes (m1n1_windows/src/hv_dchid.h). Replaces device.c, spi.c and gpio.c
 * of the J313 build: m1n1 owns the MTP coprocessor, DockChannel, trackpad
 * firmware and SMC GPIO power sequencing, so Windows only sees one 4 KiB
 * MMIO page and one edge-triggered interrupt.
 */
#include "apple_input_device.h"
#include "apple_input_avhd.h"
#include "apple_input_avhd_start.h"

static BOOLEAN AiReadParameter(WDFDRIVER Driver, PCWSTR Name, BOOLEAN Default)
{
    UNICODE_STRING value_name;
    WDFKEY parameters_key;
    ULONG value = Default ? 1u : 0u;
    NTSTATUS status;

    status = WdfDriverOpenParametersRegistryKey(
        Driver, KEY_READ, WDF_NO_OBJECT_ATTRIBUTES, &parameters_key);
    if (!NT_SUCCESS(status))
        return Default;
    RtlInitUnicodeString(&value_name, Name);
    status = WdfRegistryQueryULong(parameters_key, &value_name, &value);
    WdfRegistryClose(parameters_key);
    if (!NT_SUCCESS(status))
        return Default;
    return value == 0 ? FALSE : TRUE;
}

/* A DWORD parameter, Default when absent; values above Maximum count as absent. */
static ULONG AiReadParameterULong(WDFDRIVER Driver, PCWSTR Name, ULONG Default,
                                  ULONG Maximum)
{
    UNICODE_STRING value_name;
    WDFKEY parameters_key;
    ULONG value = Default;
    NTSTATUS status;

    status = WdfDriverOpenParametersRegistryKey(
        Driver, KEY_READ, WDF_NO_OBJECT_ATTRIBUTES, &parameters_key);
    if (!NT_SUCCESS(status))
        return Default;
    RtlInitUnicodeString(&value_name, Name);
    status = WdfRegistryQueryULong(parameters_key, &value_name, &value);
    WdfRegistryClose(parameters_key);
    if (!NT_SUCCESS(status) || value > Maximum)
        return Default;
    return value;
}

/*
 * Optional palm rules (apple_mtp.h struct ai_mtp_palm_options), all off unless
 * set under Services\AppleMtpInput\Parameters: PalmTypingDelayMs (0..2000),
 * PalmEdgeZonePercent (0..35), PalmClickSuppression (0/1). Read once per
 * device start; the touchpad applies them when it is created.
 */
static VOID AiReadPalmOptions(WDFDRIVER Driver, PAI_DEVICE_CONTEXT Context)
{
    Context->PalmOptions.typing_delay_ms = (uint16_t)AiReadParameterULong(
        Driver, L"PalmTypingDelayMs", 0u, AI_MTP_TYPING_DELAY_MAX_MS);
    Context->PalmOptions.edge_zone_percent = (uint8_t)AiReadParameterULong(
        Driver, L"PalmEdgeZonePercent", 0u, AI_MTP_EDGE_ZONE_MAX_PERCENT);
    Context->PalmOptions.suppress_palm_click =
        AiReadParameter(Driver, L"PalmClickSuppression", FALSE) ? true : false;
}

/*
 * The VHF keyboard and touchpad live as long as this device (vhf_frontend_avhd.c):
 * Microsoft's VhfDelete page recommends deleting them from the cleanup
 * callback, where no PnP or power transition of this device is in progress.
 * The device's child objects (wait locks, timer, interrupt) are already
 * deleted here: AiVhfFrontendStop must not use them.
 */
VOID AiAvhdEvtDeviceCleanup(WDFOBJECT Object)
{
    PAI_DEVICE_CONTEXT context = AiGetDeviceContext((WDFDEVICE)Object);

    PAGED_CODE();
    AiVhfFrontendStop(context);
}

NTSTATUS AppleInputCreateDevice(WDFDRIVER Driver, PWDFDEVICE_INIT DeviceInit)
{
    WDF_PNPPOWER_EVENT_CALLBACKS callbacks;
    WDF_INTERRUPT_CONFIG interrupt_config;
    WDF_OBJECT_ATTRIBUTES lock_attributes;
    WDF_OBJECT_ATTRIBUTES timer_attributes;
    WDF_TIMER_CONFIG timer_config;
    WDF_OBJECT_ATTRIBUTES attributes;
    WDFDEVICE device;
    PAI_DEVICE_CONTEXT context;
    NTSTATUS status;

    WDF_PNPPOWER_EVENT_CALLBACKS_INIT(&callbacks);
    callbacks.EvtDevicePrepareHardware = AppleInputEvtDevicePrepareHardware;
    callbacks.EvtDeviceReleaseHardware = AppleInputEvtDeviceReleaseHardware;
    callbacks.EvtDeviceD0Entry = AppleInputEvtDeviceD0Entry;
    callbacks.EvtDeviceD0EntryPostInterruptsEnabled =
        AppleInputEvtDeviceD0EntryPostInterruptsEnabled;
    callbacks.EvtDeviceD0ExitPreInterruptsDisabled =
        AppleInputEvtDeviceD0ExitPreInterruptsDisabled;
    WdfDeviceInitSetPnpPowerEventCallbacks(DeviceInit, &callbacks);

    WDF_OBJECT_ATTRIBUTES_INIT_CONTEXT_TYPE(&attributes, AI_DEVICE_CONTEXT);
    attributes.EvtCleanupCallback = AiAvhdEvtDeviceCleanup;
    status = WdfDeviceCreate(&DeviceInit, &attributes, &device);
    if (!NT_SUCCESS(status))
        return status;

    context = AiGetDeviceContext(device);
    context->Device = device;
    KeInitializeSpinLock(&context->AvhdRegisterLock);
    context->TrackpadLastReportEmpty = TRUE;
    context->KeyboardVhfState = AiVhfAbsent;
    context->TrackpadVhfState = AiVhfAbsent;
    context->Diagnostics.Version = AI_DIAGNOSTIC_SNAPSHOT_VERSION_4;
    context->Diagnostics.Size = sizeof(context->Diagnostics);
    /* J613 defaults to publishing: the INF sets these explicitly as well. */
    context->TransportOnly = AiReadParameter(Driver, L"TransportOnly", FALSE);
    context->PublishKeyboard = AiReadParameter(Driver, L"PublishKeyboard", TRUE);
    context->PublishTrackpad = AiReadParameter(Driver, L"PublishTrackpad", TRUE);
    AiReadPalmOptions(Driver, context);

    WDF_OBJECT_ATTRIBUTES_INIT(&lock_attributes);
    lock_attributes.ParentObject = device;
    status = WdfWaitLockCreate(&lock_attributes, &context->TransportLock);
    if (!NT_SUCCESS(status))
        return status;
    status = WdfWaitLockCreate(&lock_attributes, &context->FrontendLock);
    if (!NT_SUCCESS(status))
        return status;

    /* Readiness poll + missed-interrupt safety drain (see transport_avhd.c). */
    WDF_TIMER_CONFIG_INIT(&timer_config, AiTrackpadInitTimer);
    timer_config.AutomaticSerialization = FALSE;
    WDF_OBJECT_ATTRIBUTES_INIT(&timer_attributes);
    timer_attributes.ParentObject = device;
    timer_attributes.ExecutionLevel = WdfExecutionLevelPassive;
    status = WdfTimerCreate(&timer_config, &timer_attributes,
                            &context->TrackpadInitTimer);
    if (!NT_SUCCESS(status))
        return status;

    /*
     * A plain GIC SPI: DIRQL ISR that only queues the passive work item.
     * (Passive-level ISRs are meant for GPIO/secondary controllers.)
     */
    WDF_INTERRUPT_CONFIG_INIT(&interrupt_config, AiInputInterruptIsr, NULL);
    interrupt_config.EvtInterruptWorkItem = AiTransportWorker;
    interrupt_config.PassiveHandling = FALSE;
    interrupt_config.AutomaticSerialization = FALSE;
    status = WdfInterruptCreate(device, &interrupt_config,
                                WDF_NO_OBJECT_ATTRIBUTES,
                                &context->Interrupt);
    if (!NT_SUCCESS(status))
        return status;
    return AiDiagnosticsInitialize(device, context);
}

/*
 * Start diagnostics without a debugger: every PrepareHardware writes what
 * Windows assigned and how the start ended to the devnode's Device Parameters
 * key (HKLM\SYSTEM\CurrentControlSet\Enum\ACPI\APPL0613\<instance>\Device
 * Parameters) and to Services\AppleMtpInput\Parameters. Best effort: a
 * registry failure never changes the start result.
 */
static ULONG g_AiAvhdStartSequence;

static VOID AiAvhdRegistryName(WCHAR *Buffer, PCWSTR Prefix, ULONG Index,
                               PCWSTR Suffix, UNICODE_STRING *Name)
{
    ULONG at = 0;

    while (*Prefix && at < 30u)
        Buffer[at++] = *Prefix++;
    if (Index != AI_AVHD_START_NONE && at < 30u)
        Buffer[at++] = (WCHAR)(L'0' + (Index % 10u));
    while (*Suffix && at < 30u)
        Buffer[at++] = *Suffix++;
    Buffer[at] = 0;
    RtlInitUnicodeString(Name, Buffer);
}

static VOID AiAvhdRegistryULong(WDFKEY Key, PCWSTR Prefix, ULONG Index,
                                PCWSTR Suffix, ULONG Value)
{
    WCHAR buffer[32];
    UNICODE_STRING name;

    AiAvhdRegistryName(buffer, Prefix, Index, Suffix, &name);
    (VOID)WdfRegistryAssignULong(Key, &name, Value);
}

static VOID AiAvhdRegistryULongLong(WDFKEY Key, PCWSTR Prefix, ULONG Index,
                                    PCWSTR Suffix, ULONGLONG Value)
{
    WCHAR buffer[32];
    UNICODE_STRING name;

    AiAvhdRegistryName(buffer, Prefix, Index, Suffix, &name);
    (VOID)WdfRegistryAssignValue(Key, &name, REG_QWORD, (ULONG)sizeof(Value), &Value);
}

static ULONG AiAvhdSlotWord(const AI_AVHD_RESOURCE_SLOT *Slot)
{
    /* Type | ShareDisposition << 8 | Flags << 16 */
    return (ULONG)Slot->Type | ((ULONG)Slot->ShareDisposition << 8) |
           ((ULONG)Slot->Flags << 16);
}

static VOID AiAvhdWriteStartRecordToKey(WDFKEY Key,
                                        const AI_AVHD_START_RECORD *Record)
{
    const ULONG none = AI_AVHD_START_NONE;

    AiAvhdRegistryULong(Key, L"AvhdStartSequence", none, L"", g_AiAvhdStartSequence);
    AiAvhdRegistryULong(Key, L"AvhdStartReason", none, L"", Record->Reason);
    AiAvhdRegistryULong(Key, L"AvhdStartStatus", none, L"", (ULONG)Record->Status);
    AiAvhdRegistryULong(Key, L"AvhdStartFlags", none, L"", Record->Flags);
    AiAvhdRegistryULong(Key, L"AvhdRawCount", none, L"", Record->RawCount);
    AiAvhdRegistryULong(Key, L"AvhdTranslatedCount", none, L"", Record->TranslatedCount);
    AiAvhdRegistryULong(Key, L"AvhdMemoryCount", none, L"", Record->MemoryCount);
    AiAvhdRegistryULong(Key, L"AvhdInterruptCount", none, L"", Record->InterruptCount);
    AiAvhdRegistryULong(Key, L"AvhdMemoryIndex", none, L"", Record->MemoryIndex);
    AiAvhdRegistryULong(Key, L"AvhdInterruptIndex", none, L"", Record->InterruptIndex);
    AiAvhdRegistryULongLong(Key, L"AvhdMappedAddress", none, L"", Record->MappedAddress);
    AiAvhdRegistryULong(Key, L"AvhdMagic", none, L"", Record->Magic);
    AiAvhdRegistryULong(Key, L"AvhdVersion", none, L"", Record->Version);
    /* D0EntryPostInterruptsEnabled overwrites this once the transport ran. */
    AiAvhdRegistryULong(Key, L"AvhdTransportStatus", none, L"", AI_AVHD_START_NONE);
    for (ULONG index = 0; index < AI_AVHD_START_SLOTS; index++) {
        const AI_AVHD_RESOURCE_SLOT *raw = &Record->Raw[index];
        const AI_AVHD_RESOURCE_SLOT *translated = &Record->Translated[index];

        AiAvhdRegistryULong(Key, L"AvhdRaw", index, L"Type", AiAvhdSlotWord(raw));
        AiAvhdRegistryULongLong(Key, L"AvhdRaw", index, L"Start", raw->Start);
        AiAvhdRegistryULongLong(Key, L"AvhdRaw", index, L"Length", raw->Length);
        AiAvhdRegistryULong(Key, L"AvhdTrans", index, L"Type", AiAvhdSlotWord(translated));
        AiAvhdRegistryULongLong(Key, L"AvhdTrans", index, L"Start", translated->Start);
        AiAvhdRegistryULongLong(Key, L"AvhdTrans", index, L"Length", translated->Length);
    }
}

static VOID AiAvhdWriteStartRecord(WDFDEVICE Device,
                                   const AI_AVHD_START_RECORD *Record)
{
    WDFKEY key;

    if (NT_SUCCESS(WdfDeviceOpenRegistryKey(Device, PLUGPLAY_REGKEY_DEVICE,
                                            KEY_WRITE, WDF_NO_OBJECT_ATTRIBUTES,
                                            &key))) {
        AiAvhdWriteStartRecordToKey(key, Record);
        WdfRegistryClose(key);
    }
    if (NT_SUCCESS(WdfDriverOpenParametersRegistryKey(
            WdfGetDriver(), KEY_WRITE, WDF_NO_OBJECT_ATTRIBUTES, &key))) {
        AiAvhdWriteStartRecordToKey(key, Record);
        WdfRegistryClose(key);
    }
}

/* Kept for the shared prototype (apple_input_device.h); the start path uses
 * AiAvhdParseResources directly so it can record the result. */
NTSTATUS AiDeviceParseResources(WDFCMRESLIST Raw, WDFCMRESLIST Translated,
                                PAI_DEVICE_CONTEXT Context)
{
    AI_AVHD_START_RECORD record;
    NTSTATUS status = AiAvhdParseResources(Raw, Translated, &record);

    RtlZeroMemory(Context->MemoryBase, sizeof(Context->MemoryBase));
    RtlZeroMemory(Context->MemoryLength, sizeof(Context->MemoryLength));
    Context->InterruptVector = 0;
    Context->ResourcesValidated = FALSE;
    Context->AvhdStartFlags = record.Flags;
    if (!NT_SUCCESS(status))
        return status;
    Context->MemoryBase[0].QuadPart = (LONGLONG)record.MappedAddress;
    Context->MemoryLength[0] = record.MappedLength;
    Context->InterruptVector = record.InterruptVector;
    Context->ResourcesValidated = TRUE;
    return STATUS_SUCCESS;
}

NTSTATUS AppleInputEvtDevicePrepareHardware(WDFDEVICE Device, WDFCMRESLIST Raw,
                                             WDFCMRESLIST Translated)
{
    PAI_DEVICE_CONTEXT context = AiGetDeviceContext(Device);
    AI_AVHD_START_RECORD record;
    NTSTATUS status;

    g_AiAvhdStartSequence++;
    /* Fills the record (and the context) with what Windows assigned. */
    status = AiAvhdParseResources(Raw, Translated, &record);
    RtlZeroMemory(context->MemoryBase, sizeof(context->MemoryBase));
    RtlZeroMemory(context->MemoryLength, sizeof(context->MemoryLength));
    context->InterruptVector = record.InterruptVector;
    context->AvhdStartFlags = record.Flags;
    context->ResourcesValidated = FALSE;
    if (!NT_SUCCESS(status))
        goto Done;

    context->MemoryBase[0].QuadPart = (LONGLONG)record.MappedAddress;
    context->MemoryLength[0] = record.MappedLength;
    context->AvhdRegisters = MmMapIoSpaceEx(context->MemoryBase[0],
        context->MemoryLength[0], PAGE_READWRITE | PAGE_NOCACHE);
    if (!context->AvhdRegisters) {
        record.Reason = AI_AVHD_START_MAP_FAILED;
        status = STATUS_INSUFFICIENT_RESOURCES;
        goto Done;
    }
    /* Without m1n1's hook the page is unbacked: refuse to start. */
    record.Magic = AiAvhdRead(context, AI_AVHD_MAGIC);
    record.Version = AiAvhdRead(context, AI_AVHD_VERSION);
    if (record.Magic != AI_AVHD_MAGIC_VALUE) {
        record.Reason = AI_AVHD_START_BAD_MAGIC;
        status = STATUS_DEVICE_PROTOCOL_ERROR;
    } else if (record.Version < 1u) {
        record.Reason = AI_AVHD_START_BAD_VERSION;
        status = STATUS_DEVICE_PROTOCOL_ERROR;
    } else {
        context->ResourcesValidated = TRUE;
    }
    if (!NT_SUCCESS(status))
        AppleInputEvtDeviceReleaseHardware(Device, Translated);

Done:
    record.Status = status;
    AiAvhdWriteStartRecord(Device, &record);
    return status;
}

NTSTATUS AppleInputEvtDeviceReleaseHardware(WDFDEVICE Device,
                                             WDFCMRESLIST Translated)
{
    PAI_DEVICE_CONTEXT context = AiGetDeviceContext(Device);
    PUCHAR registers;
    KIRQL old_irql;

    UNREFERENCED_PARAMETER(Translated);
    AiTransportStop(context);
    /* The keyboard LED callback (VHF, any time) checks the mapping under this lock. */
    KeAcquireSpinLock(&context->AvhdRegisterLock, &old_irql);
    registers = context->AvhdRegisters;
    context->AvhdRegisters = NULL;
    KeReleaseSpinLock(&context->AvhdRegisterLock, old_irql);
    if (registers)
        MmUnmapIoSpace(registers, context->MemoryLength[0]);
    context->ResourcesValidated = FALSE;
    return STATUS_SUCCESS;
}

NTSTATUS AppleInputEvtDeviceD0Entry(WDFDEVICE Device,
                                    WDF_POWER_DEVICE_STATE PreviousState)
{
    UNREFERENCED_PARAMETER(PreviousState);
    return AiGetDeviceContext(Device)->ResourcesValidated ?
        STATUS_SUCCESS : STATUS_DEVICE_NOT_READY;
}

NTSTATUS AppleInputEvtDeviceD0EntryPostInterruptsEnabled(
    WDFDEVICE Device, WDF_POWER_DEVICE_STATE PreviousState)
{
    NTSTATUS status;
    WDFKEY key;

    UNREFERENCED_PARAMETER(PreviousState);
    status = AiTransportStart(AiGetDeviceContext(Device));
    /*
     * Reaching here means KMDF connected the interrupt (or had none to
     * connect). A Code 10 with AvhdStartReason 0 and no AvhdTransportStatus
     * therefore points at interrupt connection / D0 entry, not at the page.
     */
    if (NT_SUCCESS(WdfDeviceOpenRegistryKey(Device, PLUGPLAY_REGKEY_DEVICE,
                                            KEY_WRITE, WDF_NO_OBJECT_ATTRIBUTES,
                                            &key))) {
        AiAvhdRegistryULong(key, L"AvhdTransportStatus", AI_AVHD_START_NONE,
                            L"", (ULONG)status);
        WdfRegistryClose(key);
    }
    return status;
}

/*
 * What the optional palm rules did since the device started (Device
 * Parameters: PalmTypingRejections, PalmEdgeRejections, PalmClicksSuppressed,
 * PalmOptions = typing ms | edge percent << 16 | click suppression << 24).
 */
static VOID AiAvhdWritePalmCounters(WDFDEVICE Device, PAI_DEVICE_CONTEXT Context)
{
    const ULONG none = AI_AVHD_START_NONE;
    const struct ai_mtp_palm_options *options = &Context->PalmOptions;
    WDFKEY key;

    if (!NT_SUCCESS(WdfDeviceOpenRegistryKey(Device, PLUGPLAY_REGKEY_DEVICE,
                                             KEY_WRITE, WDF_NO_OBJECT_ATTRIBUTES,
                                             &key)))
        return;
    AiAvhdRegistryULong(key, L"PalmOptions", none, L"",
                        (ULONG)options->typing_delay_ms |
                        ((ULONG)options->edge_zone_percent << 16) |
                        (options->suppress_palm_click ? 0x01000000u : 0u));
    AiAvhdRegistryULong(key, L"PalmTypingRejections", none, L"",
                        Context->MtpTracker.counters.typing);
    AiAvhdRegistryULong(key, L"PalmEdgeRejections", none, L"",
                        Context->MtpTracker.counters.edge);
    AiAvhdRegistryULong(key, L"PalmClicksSuppressed", none, L"",
                        Context->MtpTracker.counters.clicks);
    WdfRegistryClose(key);
}

NTSTATUS AppleInputEvtDeviceD0ExitPreInterruptsDisabled(
    WDFDEVICE Device, WDF_POWER_DEVICE_STATE TargetState)
{
    PAI_DEVICE_CONTEXT context = AiGetDeviceContext(Device);

    UNREFERENCED_PARAMETER(TargetState);
    AiTransportStop(context);
    AiAvhdWritePalmCounters(Device, context);
    return STATUS_SUCCESS;
}
