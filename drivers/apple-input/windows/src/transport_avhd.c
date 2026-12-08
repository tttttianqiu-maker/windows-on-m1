/*
 * J613 transport: drains HID reports from the m1n1 AVHD page and feeds them
 * into the same VHF keyboard / Precision Touchpad pipeline as the J313 SPI
 * transport (transport.c).
 *
 *   keyboard  : MTP keyboard reports are plain HID input reports for the
 *               descriptor m1n1 received in the DockChannel INIT event; they
 *               go to the keyboard VHF unchanged.
 *   trackpad  : MTP report 0x75 (struct tp_header + n * struct tp_finger,
 *               Linux hid-magicmouse.c) goes to the J613 pipeline
 *               (trackpad_pipeline.c: native decode, contact tracking with
 *               palm confidence, Precision Touchpad or mouse report).
 *   dimensions: AVHD DIMS = multi-touch feature report 0xd9 body, parsed by
 *               the J313 axis code via ai_mtp_dimensions_parse().
 *
 * Diagnostics reuse the J313 snapshot (AppleInputDiag works unchanged):
 *   TransportPhase       AI_DISCOVERY_READY once the keyboard descriptor is in
 *   SpiTransferCount     reports read from the AVHD window
 *   FragmentFailureCount m1n1 RX_DROPS (queue overflow inside the hypervisor)
 *   PacketCrcFailureCount reports with a bad length/interface
 *
 * Power: Dx (AiTransportStop) reports every key, contact and button up and
 * leaves the VHF devices in place; D0 (AiTransportStart) discards reports
 * m1n1 queued while Windows was not listening (they describe key and finger
 * state from before the transition and would replay as phantom input) and
 * restores the keyboard LEDs.
 */
#include "apple_input_device.h"
#include "apple_input_avhd.h"
#include "apple_input_avhd_start.h"
#include "apple_mtp.h"

#define AI_AVHD_MAX_REPORTS_PER_WORKER 64u
#define AI_AVHD_POLL_STARTUP_MS 100u
#define AI_AVHD_POLL_STEADY_MS 500u
/* No interrupt resource (AI_AVHD_START_FLAG_NO_INTERRUPT): input by polling. */
#define AI_AVHD_POLL_NO_IRQ_MS 8u
#define AI_AVHD_REPORT_MAX 1024u
/* m1n1 queues at most VHID_KBD_SLOTS + VHID_MT_SLOTS (64) reports. */
#define AI_AVHD_STALE_DISCARD_MAX 256u

static UCHAR g_AiAvhdReport[AI_AVHD_REPORT_MAX];
static UCHAR g_AiAvhdDescriptor[AI_DESCRIPTOR_MAX];

static VOID AiCounterIncrement(ULONGLONG *Counter)
{
    InterlockedIncrement64((volatile LONG64 *)Counter);
}

static BOOLEAN AiAvhdOnline(PAI_DEVICE_CONTEXT Context)
{
    return Context->AvhdRegisters && Context->HardwareStarted &&
           !Context->Stopping;
}

static ULONGLONG AiAvhdNowMs(VOID)
{
    LARGE_INTEGER frequency;
    ULONGLONG count = (ULONGLONG)
        KeQueryPerformanceCounter(&frequency).QuadPart;
    ULONGLONG hz = (ULONGLONG)frequency.QuadPart;

    if (!hz)
        return 0;
    return (count / hz) * 1000ull + ((count % hz) * 1000ull) / hz;
}

/*
 * Keyboard LED output report byte from Windows (vhf_keyboard_avhd.c), any
 * IRQL <= DISPATCH_LEVEL. AvhdRegisterLock keeps the page mapped
 * (AppleInputEvtDeviceReleaseHardware unmaps under it). The value is kept
 * and written again at the next D0 entry.
 */
VOID AiAvhdWriteKeyboardLeds(PAI_DEVICE_CONTEXT Context, UCHAR Leds)
{
    KIRQL old_irql;

    if (!Context)
        return;
    KeAcquireSpinLock(&Context->AvhdRegisterLock, &old_irql);
    Context->KeyboardLeds = Leds;
    if (Context->AvhdRegisters && Context->HardwareStarted &&
        !Context->Stopping &&
        Context->AvhdVersion >= AI_AVHD_VERSION_KBD_LEDS)
        AiAvhdWrite(Context, AI_AVHD_KBD_LEDS, Leds);
    KeReleaseSpinLock(&Context->AvhdRegisterLock, old_irql);
}

/* TransportLock held. Load the keyboard descriptor once m1n1 reports it ready. */
static VOID AiAvhdLoadKeyboard(PAI_DEVICE_CONTEXT Context)
{
    const struct ai_descriptor_slot *descriptor;
    ULONG length;

    if (Context->Descriptors.keyboard.valid)
        return;
    AiAvhdWrite(Context, AI_AVHD_DESC_SEL, 0u);
    length = AiAvhdRead(Context, AI_AVHD_DESC_LEN);
    if (!length || length > AI_DESCRIPTOR_MAX || length > AI_AVHD_DESC_WINDOW)
        return;
    AiAvhdReadWindow(Context, AI_AVHD_DESC, g_AiAvhdDescriptor, length);
    if (ai_descriptor_store_put(&Context->Descriptors, 1u,
                                g_AiAvhdDescriptor, length) != AI_OK)
        return;
    descriptor = ai_descriptor_store_get(&Context->Descriptors, 1u);
    if (!descriptor)
        return;
    if (ai_hid_input_contract_parse(descriptor->bytes, descriptor->length,
                                    &Context->KeyboardInputContract) == AI_OK)
        Context->Diagnostics.KeyboardContractValid = TRUE;
    AiDiagnosticsRecordDescriptor(Context, descriptor);

    /* Keep the raw multi-touch descriptor for diagnostics (not published). */
    AiAvhdWrite(Context, AI_AVHD_DESC_SEL, 1u);
    length = AiAvhdRead(Context, AI_AVHD_DESC_LEN);
    if (length && length <= AI_DESCRIPTOR_MAX && length <= AI_AVHD_DESC_WINDOW) {
        AiAvhdReadWindow(Context, AI_AVHD_DESC, g_AiAvhdDescriptor, length);
        if (ai_descriptor_store_put(&Context->Descriptors, 2u,
                                    g_AiAvhdDescriptor, length) == AI_OK)
            AiDiagnosticsRecordDescriptor(
                Context, ai_descriptor_store_get(&Context->Descriptors, 2u));
    }
    AiAvhdWrite(Context, AI_AVHD_DESC_SEL, 0u);
    Context->Discovery.phase = AI_DISCOVERY_READY;
}

/* TransportLock held. Trackpad becomes usable once firmware + dimensions are in. */
static VOID AiAvhdLoadTrackpad(PAI_DEVICE_CONTEXT Context)
{
    UCHAR dims[AI_MTP_DIMENSIONS_SIZE];

    if (Context->TrackpadInit.phase == AI_TRACKPAD_INIT_READY ||
        Context->TrackpadInit.phase == AI_TRACKPAD_INIT_OFFLINE)
        return;
    AiAvhdReadWindow(Context, AI_AVHD_DIMS, dims, sizeof(dims));
    if (ai_mtp_dimensions_parse(dims, &Context->TrackpadInit.dimensions) != AI_OK ||
        ai_trackpad_axis_contract_from_dimensions(
            &Context->TrackpadInit.dimensions,
            &Context->TrackpadAxisContract) != AI_OK) {
        Context->TrackpadInit.phase = AI_TRACKPAD_INIT_OFFLINE;
        AiCounterIncrement(&Context->Diagnostics.OfflineCount);
        return;
    }
    AiTrackpadRecordAxisDiagnostics(Context);
    Context->TrackpadInit.phase = AI_TRACKPAD_INIT_READY;
}

/* TransportLock held. Returns TRUE once everything m1n1 offers is published. */
static BOOLEAN AiAvhdRefreshReadiness(PAI_DEVICE_CONTEXT Context)
{
    ULONG status = AiAvhdRead(Context, AI_AVHD_STATUS);
    BOOLEAN keyboard_done = TRUE;
    BOOLEAN trackpad_done = TRUE;

    if (status & AI_AVHD_STATUS_KEYBOARD)
        AiAvhdLoadKeyboard(Context);
    if ((status & (AI_AVHD_STATUS_TRACKPAD | AI_AVHD_STATUS_DIMS)) ==
        (AI_AVHD_STATUS_TRACKPAD | AI_AVHD_STATUS_DIMS))
        AiAvhdLoadTrackpad(Context);

    /* TransportOnly never publishes: nothing to wait for (else: 100 ms poll forever). */
    if (!Context->TransportOnly && Context->PublishKeyboard &&
        !Context->KeyboardPublicationFailed &&
        Context->KeyboardVhfState != AiVhfRunning)
        keyboard_done = FALSE;
    if (!Context->TransportOnly && Context->PublishTrackpad &&
        !Context->TrackpadPublicationFailed &&
        Context->TrackpadInit.phase != AI_TRACKPAD_INIT_OFFLINE &&
        Context->TrackpadVhfState != AiVhfRunning)
        trackpad_done = FALSE;

    if ((!keyboard_done && Context->Descriptors.keyboard.valid) ||
        (!trackpad_done && Context->TrackpadInit.phase == AI_TRACKPAD_INIT_READY))
        (VOID)AiVhfFrontendPublish(Context, AiAvhdNowMs());
    Context->Diagnostics.FragmentFailureCount =
        AiAvhdRead(Context, AI_AVHD_RX_DROPS);
    return keyboard_done && trackpad_done;
}

static VOID AiAvhdDispatchKeyboard(PAI_DEVICE_CONTEXT Context,
                                   UCHAR *Report, ULONG Length)
{
    const struct ai_hid_input_contract *contract =
        &Context->KeyboardInputContract;
    NTSTATUS status;

    AiCounterIncrement(&Context->Diagnostics.KeyboardReportCount);
    /*
     * Like Linux hid_report_raw_event(): zero-pad a short report and drop
     * trailing bytes of a long one, so the size matches the descriptor.
     */
    if (contract->valid && Length) {
        ULONG expected = contract->bytes_by_id[
            contract->uses_report_ids ? Report[0] : 0u];
        if (expected && expected <= AI_AVHD_REPORT_MAX && Length != expected) {
            if (Length < expected)
                RtlZeroMemory(Report + Length, expected - Length);
            Length = expected;
        }
    }
    if (!contract->valid ||
        !ai_hid_input_report_valid(&Context->KeyboardInputContract,
                                   Report, Length, NULL)) {
        AiCounterIncrement(&Context->Diagnostics.KeyboardReportRejectedCount);
        return;
    }
    AiCounterIncrement(&Context->Diagnostics.KeyboardReportAcceptedCount);
    AiTrackpadPipelineNoteKeyboard(Context, Report, Length);
    if (Context->TransportOnly || !Context->PublishKeyboard)
        return;
    status = AiVhfFrontendSubmitKeyboard(Context, Report, Length);
    Context->Diagnostics.KeyboardVhfLastStatus = status;
    if (NT_SUCCESS(status))
        AiCounterIncrement(&Context->Diagnostics.KeyboardReportSubmittedCount);
    else
        AiCounterIncrement(&Context->Diagnostics.KeyboardVhfSubmissionFailureCount);
}

static VOID AiAvhdDispatchTrackpad(PAI_DEVICE_CONTEXT Context,
                                   const UCHAR *Report, ULONG Length)
{
    AiCounterIncrement(&Context->Diagnostics.TrackpadReportCount);
    /* Other multi-touch report IDs (status, etc.) are not touch frames. */
    if (Length == 0 || Report[0] != AI_MTP_TRACKPAD_REPORT_ID)
        return;
    (VOID)AiTrackpadPipelineProcessMtp(Context, Report, Length);
}

/* TransportLock held. Pop up to Budget reports; returns the number drained. */
static ULONG AiAvhdDrain(PAI_DEVICE_CONTEXT Context, ULONG Budget)
{
    ULONG drained = 0;

    while (drained < Budget && AiAvhdOnline(Context)) {
        ULONG length = AiAvhdRead(Context, AI_AVHD_RX_LEN);
        ULONG iface;

        if (!length)
            break;
        iface = AiAvhdRead(Context, AI_AVHD_RX_IFACE);
        if (length > AI_AVHD_REPORT_MAX || length > AI_AVHD_REPORT_WINDOW) {
            AiCounterIncrement(&Context->Diagnostics.PacketCrcFailureCount);
            AiAvhdWrite(Context, AI_AVHD_RX_POP, 1u);
            drained++;
            continue;
        }
        AiAvhdReadWindow(Context, AI_AVHD_REPORT, g_AiAvhdReport, length);
        AiAvhdWrite(Context, AI_AVHD_RX_POP, 1u);
        AiCounterIncrement(&Context->Diagnostics.SpiTransferCount);
        drained++;

        if (iface == AI_AVHD_IFACE_KEYBOARD)
            AiAvhdDispatchKeyboard(Context, g_AiAvhdReport, length);
        else if (iface == AI_AVHD_IFACE_TRACKPAD)
            AiAvhdDispatchTrackpad(Context, g_AiAvhdReport, length);
        else
            AiCounterIncrement(&Context->Diagnostics.PacketCrcFailureCount);
    }
    return drained;
}

BOOLEAN AiInputInterruptIsr(WDFINTERRUPT Interrupt, ULONG MessageID)
{
    PAI_DEVICE_CONTEXT context = AiGetDeviceContext(
        WdfInterruptGetDevice(Interrupt));

    UNREFERENCED_PARAMETER(MessageID);
    /* Edge-triggered and not shared: always ours. */
    AiCounterIncrement(&context->Diagnostics.InterruptCount);
    if (!context->HardwareStarted || context->Stopping) {
        if (context->AvhdRegisters)
            AiAvhdWrite(context, AI_AVHD_IRQ_ACK, 1u);
        return TRUE;
    }
    if (WdfInterruptQueueWorkItemForIsr(Interrupt))
        AiCounterIncrement(&context->Diagnostics.WorkerQueuedCount);
    return TRUE;
}

VOID AiTransportWorker(WDFINTERRUPT Interrupt, WDFOBJECT AssociatedObject)
{
    PAI_DEVICE_CONTEXT context = AiGetDeviceContext(
        WdfInterruptGetDevice(Interrupt));

    UNREFERENCED_PARAMETER(AssociatedObject);
    WdfWaitLockAcquire(context->TransportLock, NULL);
    if (AiAvhdOnline(context)) {
        (VOID)AiAvhdDrain(context, AI_AVHD_MAX_REPORTS_PER_WORKER);
        /*
         * Re-arm after draining. A report queued between the drain and this
         * write is picked up by m1n1's next tick, which re-injects because
         * its queue is non-empty.
         */
        AiAvhdWrite(context, AI_AVHD_IRQ_ACK, 1u);
    }
    WdfWaitLockRelease(context->TransportLock);
    AiCounterIncrement(&context->Diagnostics.WorkerCompletedCount);
    AiDiagnosticsPublish(context);
}

/*
 * Periodic: brings the VHF devices up as m1n1 reports them ready (the
 * trackpad needs its firmware and dimensions first), and drains anything a
 * lost interrupt left behind.
 */
static ULONG AiAvhdNextPollMs(PAI_DEVICE_CONTEXT Context, BOOLEAN Settled)
{
    if (Context->AvhdStartFlags & AI_AVHD_START_FLAG_NO_INTERRUPT)
        return AI_AVHD_POLL_NO_IRQ_MS;
    /* Fast polling only while something is still coming up after D0 entry. */
    if (Settled || AiAvhdNowMs() - Context->TransportStartMs >= AI_AVHD_STARTUP_WINDOW_MS)
        return AI_AVHD_POLL_STEADY_MS;
    return AI_AVHD_POLL_STARTUP_MS;
}

VOID AiTrackpadInitTimer(WDFTIMER Timer)
{
    PAI_DEVICE_CONTEXT context = AiGetDeviceContext(
        (WDFDEVICE)WdfTimerGetParentObject(Timer));
    BOOLEAN settled;

    WdfWaitLockAcquire(context->TransportLock, NULL);
    if (AiAvhdOnline(context)) {
        settled = AiAvhdRefreshReadiness(context);
        if (AiAvhdDrain(context, AI_AVHD_MAX_REPORTS_PER_WORKER))
            AiAvhdWrite(context, AI_AVHD_IRQ_ACK, 1u);
        /*
         * Re-arm under the lock: AiTransportStop clears HardwareStarted under
         * the same lock before WdfTimerStop, so a stopping transport is never
         * re-armed behind its back.
         */
        WdfTimerStart(context->TrackpadInitTimer, WDF_REL_TIMEOUT_IN_MS(
            AiAvhdNextPollMs(context, settled)));
    }
    AiDiagnosticsPublish(context);
    WdfWaitLockRelease(context->TransportLock);
}

/* TransportLock held. Drop what m1n1 queued before this D0 entry. */
static VOID AiAvhdDiscardStale(PAI_DEVICE_CONTEXT Context)
{
    ULONG discarded = 0;

    while (discarded < AI_AVHD_STALE_DISCARD_MAX &&
           AiAvhdRead(Context, AI_AVHD_RX_LEN) != 0u) {
        AiAvhdWrite(Context, AI_AVHD_RX_POP, 1u);
        discarded++;
    }
    Context->StaleReportsDiscarded += discarded;
}

NTSTATUS AiTransportStart(PAI_DEVICE_CONTEXT Context)
{
    KIRQL old_irql;
    UCHAR leds;

    if (!Context || !Context->ResourcesValidated || !Context->AvhdRegisters)
        return STATUS_DEVICE_NOT_READY;
    WdfTimerStop(Context->TrackpadInitTimer, TRUE);
    WdfWaitLockAcquire(Context->TransportLock, NULL);
    AI_MEMSET(&Context->Discovery, sizeof(Context->Discovery));
    AI_MEMSET(&Context->TrackpadInit, sizeof(Context->TrackpadInit));
    AI_MEMSET(&Context->TrackpadTracker, sizeof(Context->TrackpadTracker));
    ai_mtp_tracker_reset(&Context->MtpTracker);
    ai_mtp_mouse_reset(&Context->MtpMouse);
    Context->TrackpadLastReportEmpty = TRUE;
    /*
     * A keyboard VHF device from before Dx keeps the descriptor Windows
     * already has; otherwise take m1n1's again.
     */
    if (Context->KeyboardVhfState != AiVhfRunning) {
        ai_descriptor_store_reset(&Context->Descriptors);
        AI_MEMSET(&Context->KeyboardInputContract,
                  sizeof(Context->KeyboardInputContract));
    } else {
        Context->Discovery.phase = AI_DISCOVERY_READY;
    }
    Context->KeyboardPublicationFailed = FALSE;
    Context->KeyboardVhfFailures = 0;
    Context->KeyboardVhfRetryMs = 0;
    Context->TrackpadVhfFailures = 0;
    Context->TrackpadVhfRetryMs = 0;
    Context->TransportStartMs = AiAvhdNowMs();
    Context->AvhdVersion = AiAvhdRead(Context, AI_AVHD_VERSION);
    AiAvhdDiscardStale(Context);
    RtlZeroMemory(&Context->Diagnostics, sizeof(Context->Diagnostics));
    Context->Diagnostics.Version = AI_DIAGNOSTIC_SNAPSHOT_VERSION_4;
    Context->Diagnostics.Size = sizeof(Context->Diagnostics);
    if (Context->KeyboardVhfState == AiVhfRunning) {
        /*
         * The keyboard kept its descriptor over Dx, so AiAvhdLoadKeyboard
         * does not run again: record it here, or AppleInputDiag shows no
         * descriptor and an invalid keyboard contract after every resume.
         */
        Context->Diagnostics.KeyboardContractValid =
            Context->KeyboardInputContract.valid ? TRUE : FALSE;
        AiDiagnosticsRecordDescriptor(
            Context, ai_descriptor_store_get(&Context->Descriptors, 1u));
        AiDiagnosticsRecordDescriptor(
            Context, ai_descriptor_store_get(&Context->Descriptors, 2u));
    }
    Context->TrackpadScanTime100us = 0;
    Context->TrackpadConsecutiveSubmissionFailures = 0;
    Context->TrackpadPublicationFailed = FALSE;
    KeAcquireSpinLock(&Context->AvhdRegisterLock, &old_irql);
    Context->Stopping = FALSE;
    Context->HardwareStarted = TRUE;
    leds = Context->KeyboardLeds;
    KeReleaseSpinLock(&Context->AvhdRegisterLock, old_irql);
    /* m1n1 keeps its own copy; this covers an m1n1 that started over. */
    if (Context->AvhdVersion >= AI_AVHD_VERSION_KBD_LEDS)
        AiAvhdWriteKeyboardLeds(Context, leds);
    AiCounterIncrement(&Context->Diagnostics.ResetCount);
    (VOID)AiAvhdRefreshReadiness(Context);
    /* Release an interrupt m1n1 may have raised before we were listening. */
    AiAvhdWrite(Context, AI_AVHD_IRQ_ACK, 1u);
    AiDiagnosticsPublish(Context);
    WdfWaitLockRelease(Context->TransportLock);
    WdfTimerStart(Context->TrackpadInitTimer,
                  WDF_REL_TIMEOUT_IN_MS(AiAvhdNextPollMs(Context, FALSE)));
    return STATUS_SUCCESS;
}

/*
 * Dx (and ReleaseHardware): stop listening and report everything up. The VHF
 * devices stay until device cleanup (AiAvhdEvtDeviceCleanup).
 */
VOID AiTransportStop(PAI_DEVICE_CONTEXT Context)
{
    BOOLEAN was_started;
    KIRQL old_irql;

    if (!Context)
        return;
    /*
     * The ISR reads these without the lock; the timer re-arms under
     * TransportLock, so taking it once lets an in-flight timer finish (and
     * re-arm) before WdfTimerStop below cancels it.
     */
    KeAcquireSpinLock(&Context->AvhdRegisterLock, &old_irql);
    was_started = Context->HardwareStarted;
    Context->Stopping = TRUE;
    Context->HardwareStarted = FALSE;
    KeReleaseSpinLock(&Context->AvhdRegisterLock, old_irql);
    WdfWaitLockAcquire(Context->TransportLock, NULL);
    WdfWaitLockRelease(Context->TransportLock);
    WdfTimerStop(Context->TrackpadInitTimer, TRUE);
    WdfWaitLockAcquire(Context->TransportLock, NULL);
    if (was_started)
        AiVhfFrontendQuiesce(Context);
    Context->TrackpadInit.phase = AI_TRACKPAD_INIT_IDLE;
    AiDiagnosticsPublish(Context);
    WdfWaitLockRelease(Context->TransportLock);
}
