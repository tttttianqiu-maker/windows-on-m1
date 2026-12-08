/*
 * J613 Precision Touchpad VHF device (AppleMtpInput): vhf_trackpad.c with the
 * version 2 descriptor (apple_mtp_ptp_descriptor.h: + mouse collection) and
 * both input reports (1 = touchpad, 6 = mouse). Feature reports 2..5 are the
 * J313 ones (apple_precision_touchpad.c).
 */
#include "apple_input_device.h"

#define AI_PTP_VHF_VENDOR_ID 0x05acu
#define AI_PTP_VHF_PRODUCT_ID 0x0000u
#define AI_PTP_VHF_VERSION 0x0002u

static VOID AiTrackpadCounterIncrement(ULONGLONG *Counter)
{
    InterlockedIncrement64((volatile LONG64 *)Counter);
}

static SIZE_T AiTrackpadFeatureReportSize(UCHAR ReportId)
{
    switch (ReportId) {
    case AI_PTP_REPORT_CAPABILITIES:
        return AI_PTP_CAPABILITIES_REPORT_SIZE;
    case AI_PTP_REPORT_CERTIFICATION:
        return AI_PTP_CERTIFICATION_REPORT_SIZE;
    case AI_PTP_REPORT_INPUT_MODE:
        return AI_PTP_INPUT_MODE_REPORT_SIZE;
    case AI_PTP_REPORT_SELECTIVE:
        return AI_PTP_SELECTIVE_REPORT_SIZE;
    default:
        return 0;
    }
}

static NTSTATUS AiTrackpadProtocolStatus(enum ai_status Status)
{
    switch (Status) {
    case AI_OK:
        return STATUS_SUCCESS;
    case AI_ERR_ARGUMENT:
        return STATUS_INVALID_PARAMETER;
    case AI_ERR_LENGTH:
        return STATUS_INVALID_BUFFER_SIZE;
    case AI_ERR_PROTOCOL:
        return STATUS_NOT_SUPPORTED;
    default:
        return STATUS_UNSUCCESSFUL;
    }
}

VOID AiTrackpadVhfGetFeature(
    PVOID VhfClientContext,
    VHFOPERATIONHANDLE VhfOperationHandle,
    PVOID VhfOperationContext,
    PHID_XFER_PACKET HidTransferPacket)
{
    PAI_DEVICE_CONTEXT Context = (PAI_DEVICE_CONTEXT)VhfClientContext;
    struct ai_ptp_feature_state features;
    enum ai_status protocol_status;
    NTSTATUS status = STATUS_INVALID_PARAMETER;
    SIZE_T expected;
    size_t length = 0;
    KIRQL old_irql;

    UNREFERENCED_PARAMETER(VhfOperationContext);
    if (!Context || !HidTransferPacket ||
        !HidTransferPacket->reportBuffer)
        goto Complete;
    expected = AiTrackpadFeatureReportSize(HidTransferPacket->reportId);
    if (!expected) {
        status = STATUS_NOT_SUPPORTED;
        goto Complete;
    }
    /* Requester-owned storage: it only has to hold the whole report. */
    if (HidTransferPacket->reportBufferLen < expected) {
        status = STATUS_INVALID_BUFFER_SIZE;
        goto Complete;
    }

    KeAcquireSpinLock(&Context->TrackpadVhf.FeatureLock, &old_irql);
    features = Context->TrackpadVhf.Features;
    KeReleaseSpinLock(&Context->TrackpadVhf.FeatureLock, old_irql);
    protocol_status = ai_ptp_get_feature(
        &features, HidTransferPacket->reportId,
        HidTransferPacket->reportBuffer,
        HidTransferPacket->reportBufferLen, &length);
    status = AiTrackpadProtocolStatus(protocol_status);
    if (NT_SUCCESS(status))
        HidTransferPacket->reportBufferLen = (ULONG)length;

Complete:
    if (Context) {
        AiTrackpadCounterIncrement(
            &Context->Diagnostics.TrackpadGetFeatureCount);
        Context->Diagnostics.TrackpadFeatureLastStatus = status;
    }
    (VOID)VhfAsyncOperationComplete(VhfOperationHandle, status);
}

/*
 * Input Mode (4) and Selective Reporting (5), Microsoft "Configuration
 * Collection": a mode switch while contacts are down reports everything up
 * through the old collection and switches once all contacts are up
 * (ai_ptp_set_feature + AiTrackpadPipelineProcessMtp).
 */
VOID AiTrackpadVhfSetFeature(
    PVOID VhfClientContext,
    VHFOPERATIONHANDLE VhfOperationHandle,
    PVOID VhfOperationContext,
    PHID_XFER_PACKET HidTransferPacket)
{
    PAI_DEVICE_CONTEXT Context = (PAI_DEVICE_CONTEXT)VhfClientContext;
    enum ai_status protocol_status;
    NTSTATUS status = STATUS_INVALID_PARAMETER;
    SIZE_T expected;
    bool neutral_required = false;
    KIRQL old_irql;

    UNREFERENCED_PARAMETER(VhfOperationContext);
    if (!Context || !HidTransferPacket ||
        !HidTransferPacket->reportBuffer)
        goto Complete;
    expected = AiTrackpadFeatureReportSize(HidTransferPacket->reportId);
    if (expected != AI_PTP_INPUT_MODE_REPORT_SIZE &&
        expected != AI_PTP_SELECTIVE_REPORT_SIZE) {
        status = STATUS_NOT_SUPPORTED;
        goto Complete;
    }
    if (HidTransferPacket->reportBufferLen != expected ||
        HidTransferPacket->reportBuffer[0] != HidTransferPacket->reportId) {
        status = STATUS_INVALID_BUFFER_SIZE;
        goto Complete;
    }

    KeAcquireSpinLock(&Context->TrackpadVhf.FeatureLock, &old_irql);
    protocol_status = ai_ptp_set_feature(
        &Context->TrackpadVhf.Features, HidTransferPacket->reportId,
        HidTransferPacket->reportBuffer,
        HidTransferPacket->reportBufferLen,
        Context->TrackpadVhf.ContactsActive ? true : false,
        &neutral_required);
    if (protocol_status == AI_OK && neutral_required)
        Context->TrackpadVhf.NeutralRequired = TRUE;
    KeReleaseSpinLock(&Context->TrackpadVhf.FeatureLock, old_irql);
    status = AiTrackpadProtocolStatus(protocol_status);

Complete:
    if (Context) {
        AiTrackpadCounterIncrement(
            &Context->Diagnostics.TrackpadSetFeatureCount);
        Context->Diagnostics.TrackpadFeatureLastStatus = status;
    }
    (VOID)VhfAsyncOperationComplete(VhfOperationHandle, status);
}

NTSTATUS AiTrackpadVhfStart(PAI_DEVICE_CONTEXT Context)
{
    VHF_CONFIG config;
    VHFHANDLE handle = NULL;
    NTSTATUS status;

    PAGED_CODE();
    if (!Context || !Context->Device)
        return STATUS_INVALID_PARAMETER;
    if (Context->TrackpadInit.phase != AI_TRACKPAD_INIT_READY)
        return STATUS_DEVICE_NOT_READY;
    if (Context->TrackpadVhf.Handle)
        return STATUS_SUCCESS;
    if (!Context->TrackpadAxisContract.valid ||
        !AiMtpPtpDescriptorBuild(Context->TrackpadVhf.ReportDescriptor,
                                 sizeof(Context->TrackpadVhf.ReportDescriptor),
                                 &Context->TrackpadAxisContract))
        return STATUS_DEVICE_PROTOCOL_ERROR;
    AiTrackpadRecordAxisDiagnostics(Context);
    /* optional palm rules: the edge strips need the pad's x range */
    ai_mtp_tracker_configure(&Context->MtpTracker, &Context->PalmOptions,
                             &Context->TrackpadAxisContract);

    /* A new device starts in mouse mode with everything reported (Microsoft defaults). */
    KeInitializeSpinLock(&Context->TrackpadVhf.FeatureLock);
    ai_ptp_feature_init(&Context->TrackpadVhf.Features);
    Context->TrackpadVhf.ContactsActive = FALSE;
    Context->TrackpadVhf.NeutralRequired = FALSE;
    Context->TrackpadVhf.Running = FALSE;
    Context->TrackpadReportedMode = 0u;
    Context->TrackpadLastReportEmpty = TRUE;
    ai_mtp_mouse_reset(&Context->MtpMouse);

    VHF_CONFIG_INIT(
        &config, WdfDeviceWdmGetDeviceObject(Context->Device),
        (USHORT)AI_MTP_PTP_DESCRIPTOR_SIZE,
        Context->TrackpadVhf.ReportDescriptor);
    config.VhfClientContext = Context;
    config.EvtVhfAsyncOperationGetFeature = AiTrackpadVhfGetFeature;
    config.EvtVhfAsyncOperationSetFeature = AiTrackpadVhfSetFeature;
    config.VendorID = AI_PTP_VHF_VENDOR_ID;
    config.ProductID = AI_PTP_VHF_PRODUCT_ID;
    config.VersionNumber = AI_PTP_VHF_VERSION;
    status = VhfCreate(&config, &handle);
    if (!NT_SUCCESS(status))
        return status;
    status = VhfStart(handle);
    if (!NT_SUCCESS(status)) {
        VhfDelete(handle, TRUE);
        return status;
    }
    Context->TrackpadVhf.Handle = handle;
    Context->TrackpadVhf.Running = TRUE;
    return STATUS_SUCCESS;
}

NTSTATUS AiTrackpadVhfSubmit(PAI_DEVICE_CONTEXT Context,
                             const UCHAR *Report, SIZE_T Length)
{
    HID_XFER_PACKET packet;

    if (!Context || !Context->TrackpadVhf.Handle ||
        !Context->TrackpadVhf.Running)
        return STATUS_DEVICE_NOT_READY;
    if (!Report ||
        !((Length == AI_PTP_INPUT_REPORT_SIZE && Report[0] == AI_PTP_REPORT_INPUT) ||
          (Length == AI_MTP_MOUSE_REPORT_SIZE && Report[0] == AI_MTP_MOUSE_REPORT_ID)))
        return STATUS_INVALID_BUFFER_SIZE;
    RtlZeroMemory(&packet, sizeof(packet));
    packet.reportBuffer = (PUCHAR)Report;
    packet.reportBufferLen = (ULONG)Length;
    packet.reportId = Report[0];
    return VhfReadReportSubmit(Context->TrackpadVhf.Handle, &packet);
}

VOID AiTrackpadVhfStop(PAI_DEVICE_CONTEXT Context)
{
    VHFHANDLE handle;

    PAGED_CODE();
    if (!Context)
        return;
    handle = Context->TrackpadVhf.Handle;
    Context->TrackpadVhf.Running = FALSE;
    Context->TrackpadVhf.Handle = NULL;
    if (handle)
        VhfDelete(handle, TRUE);
}
