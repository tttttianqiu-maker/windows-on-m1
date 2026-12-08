/*
 * J613 trackpad pipeline (AppleMtpInput only): MTP report 0x75 ->
 * ai_mtp_touch_decode -> ai_mtp_tracker_update -> Precision Touchpad input
 * report 1 (input mode 3) or mouse input report 6 (input mode 0) -> VHF.
 *
 * Input mode switches follow Microsoft "Configuration Collection": while
 * contacts are down a switch first reports every contact and button up
 * through the collection that was in use, sends nothing more until all
 * contacts are up, and only then reports through the new collection
 * (contacts still down at the switch stay suppressed until they lift).
 *
 * Diagnostics (AppleInputDiag, snapshot v4):
 *   TrackpadActiveCount     contacts with Tip set in the last frame
 *   TrackpadAdmittedCount   of those, contacts with Confidence set (not palms)
 *   TrackpadSuppressedCount contacts beyond the fifth or held over a mode switch
 */
#include "apple_input_device.h"

static VOID AiCounterIncrement(ULONGLONG *Counter)
{
    InterlockedIncrement64((volatile LONG64 *)Counter);
}

static ULONGLONG AiNowMicroseconds(VOID)
{
    LARGE_INTEGER frequency;
    ULONGLONG count = (ULONGLONG)
        KeQueryPerformanceCounter(&frequency).QuadPart;
    ULONGLONG hz = (ULONGLONG)frequency.QuadPart;

    if (!hz)
        return 0;
    return (count / hz) * 1000000ull +
           ((count % hz) * 1000000ull) / hz;
}

static USHORT AiTrackpadNextScanTime(PAI_DEVICE_CONTEXT Context)
{
    USHORT next = (USHORT)(AiNowMicroseconds() / 100u);

    if (next == Context->TrackpadScanTime100us)
        next++;
    Context->TrackpadScanTime100us = next;
    return Context->TrackpadScanTime100us;
}

static VOID AiTrackpadReject(PAI_DEVICE_CONTEXT Context,
                             enum AI_TRACKPAD_REJECTION Reason)
{
    AiCounterIncrement(&Context->Diagnostics.TrackpadReportRejectedCount);
    Context->Diagnostics.TrackpadLastRejection = (ULONG)Reason;
}

static BOOLEAN AiTrackpadPipelineOpen(PAI_DEVICE_CONTEXT Context)
{
    return Context->TrackpadInit.phase == AI_TRACKPAD_INIT_READY &&
           !Context->TransportOnly && Context->PublishTrackpad &&
           !Context->TrackpadPublicationFailed &&
           Context->TrackpadVhfState == AiVhfRunning;
}

static VOID AiTrackpadSubmit(PAI_DEVICE_CONTEXT Context, const UCHAR *Report,
                             SIZE_T Length)
{
    NTSTATUS status = AiVhfFrontendSubmitTrackpad(Context, Report, Length);

    Context->Diagnostics.TrackpadVhfLastStatus = status;
    if (NT_SUCCESS(status)) {
        if (Length == AI_PTP_INPUT_REPORT_SIZE && Report[0] == AI_PTP_REPORT_INPUT) {
            /* what Windows now has down (AiTrackpadPtpLiftAll) */
            RtlCopyMemory(Context->TrackpadLastPtpReport, Report,
                          AI_PTP_INPUT_REPORT_SIZE);
            Context->TrackpadLastPtpValid = TRUE;
        }
        Context->TrackpadConsecutiveSubmissionFailures = 0;
        Context->Diagnostics.TrackpadLastRejection = AiTrackpadRejectNone;
        AiCounterIncrement(&Context->Diagnostics.TrackpadReportSubmittedCount);
        return;
    }
    /*
     * The VHF device stays: a full VHF queue or a device that is going away
     * loses this report only. (The J313 build tears the device down.)
     */
    AiCounterIncrement(&Context->Diagnostics.TrackpadVhfSubmissionFailureCount);
    AiTrackpadReject(Context, AiTrackpadRejectSubmit);
    Context->TrackpadConsecutiveSubmissionFailures++;
}

/*
 * Touchpad report 1 that lifts everything Windows has down: each contact
 * with Tip set in the last report Windows accepted, again with its id and
 * position but Tip clear, and the button up. Contacts Windows never saw down
 * (touched down in this frame, or while a mode switch was pending) are not
 * reported: a Tip-clear report is the end of a contact Windows already
 * tracks. Returns 0 when nothing is held.
 */
static size_t AiTrackpadPtpLiftAll(PAI_DEVICE_CONTEXT Context,
                                   UCHAR Report[AI_PTP_INPUT_REPORT_SIZE])
{
    const UCHAR *last = Context->TrackpadLastPtpReport;
    UCHAR count = 0;
    UCHAR index;
    USHORT scan;

    if (!Context->TrackpadLastPtpValid)
        return 0;
    RtlZeroMemory(Report, AI_PTP_INPUT_REPORT_SIZE);
    Report[0] = AI_PTP_REPORT_INPUT;
    for (index = 0; index < last[33] && index < AI_PTP_MAX_CONTACTS; index++) {
        const UCHAR *contact = last + 1u + (SIZE_T)index * 6u;

        if (!(contact[0] & 2u))
            continue;
        RtlCopyMemory(Report + 1u + (SIZE_T)count * 6u, contact, 6u);
        Report[1u + (SIZE_T)count * 6u] &= 0xfdu;   /* Tip Switch clear (MSVC C4310 on (UCHAR)~2u) */
        count++;
    }
    if (count == 0u && last[34] == 0u)
        return 0;
    scan = AiTrackpadNextScanTime(Context);
    Report[31] = (UCHAR)scan;
    Report[32] = (UCHAR)(scan >> 8);
    Report[33] = count;
    return AI_PTP_INPUT_REPORT_SIZE;
}

/*
 * Report every contact and the button up through the collection of Mode, and
 * keep contacts that are still down out of later reports.
 */
static VOID AiTrackpadRelease(PAI_DEVICE_CONTEXT Context, UCHAR Mode)
{
    UCHAR report[AI_PTP_INPUT_REPORT_SIZE];
    size_t length = 0;

    if (Mode == 3u) {
        length = AiTrackpadPtpLiftAll(Context, report);
    } else if (Context->MtpMouse.buttons != 0u) {
        if (ai_mtp_mouse_encode_release(&Context->MtpMouse, report,
                                        sizeof(report), &length) != AI_OK)
            length = 0;
    }
    ai_mtp_tracker_suppress(&Context->MtpTracker);
    ai_mtp_mouse_reset(&Context->MtpMouse);
    Context->TrackpadLastReportEmpty = TRUE;
    if (length)
        AiTrackpadSubmit(Context, report, length);
}

/*
 * An input mode switch that took effect at once (nothing on the surface when
 * Windows set it, ai_ptp_set_feature) can still leave the button down in the
 * old collection: a click held with no contact. Report it up there before
 * the new collection takes over, or Windows keeps that button pressed.
 */
static VOID AiTrackpadReleaseButton(PAI_DEVICE_CONTEXT Context, UCHAR Mode)
{
    UCHAR report[AI_PTP_INPUT_REPORT_SIZE];
    size_t length = 0;

    if (Mode == 3u) {
        length = AiTrackpadPtpLiftAll(Context, report);
    } else if (Context->MtpMouse.buttons != 0u) {
        if (ai_mtp_mouse_encode_release(&Context->MtpMouse, report,
                                        sizeof(report), &length) != AI_OK)
            length = 0;
    }
    if (length)
        AiTrackpadSubmit(Context, report, length);
}

NTSTATUS AiTrackpadPipelineProcessMtp(
    PAI_DEVICE_CONTEXT Context, const UCHAR *Report, SIZE_T Length)
{
    struct ai_mtp_frame frame;
    struct ai_mtp_out_frame output;
    struct ai_ptp_feature_state features;
    UCHAR report[AI_PTP_INPUT_REPORT_SIZE];
    size_t report_length = 0;
    enum ai_status protocol_status;
    bool neutral_required;
    KIRQL old_irql;

    if (!Context || !Report)
        return STATUS_INVALID_PARAMETER;
    if (!AiTrackpadPipelineOpen(Context))
        return STATUS_SUCCESS;

    if (ai_mtp_touch_decode(Report, Length, &frame) != AI_OK) {
        AiTrackpadReject(Context, AiTrackpadRejectDecode);
        return STATUS_SUCCESS;
    }
    AiCounterIncrement(&Context->Diagnostics.TrackpadReportDecodedCount);
    if (ai_mtp_tracker_update_at(&Context->MtpTracker, &frame,
                                 AiNowMicroseconds() / 1000u, &output) != AI_OK) {
        ai_mtp_tracker_reset(&Context->MtpTracker);
        AiTrackpadReject(Context, AiTrackpadRejectTrack);
        return STATUS_SUCCESS;
    }
    Context->Diagnostics.TrackpadActiveCount = output.active_count;
    Context->Diagnostics.TrackpadAdmittedCount = output.confident_count;
    Context->Diagnostics.TrackpadSuppressedCount = output.suppressed_count;

    KeAcquireSpinLock(&Context->TrackpadVhf.FeatureLock, &old_irql);
    /* Physically down, suppressed and palm contacts included. */
    Context->TrackpadVhf.ContactsActive = frame.count != 0u ? TRUE : FALSE;
    (VOID)ai_ptp_feature_contacts_update(&Context->TrackpadVhf.Features,
                                         frame.count != 0u);
    neutral_required = Context->TrackpadVhf.NeutralRequired ? true : false;
    Context->TrackpadVhf.NeutralRequired = FALSE;
    if (ai_ptp_feature_take_neutral(&Context->TrackpadVhf.Features))
        neutral_required = true;
    features = Context->TrackpadVhf.Features;
    KeReleaseSpinLock(&Context->TrackpadVhf.FeatureLock, old_irql);

    if (neutral_required) {
        AiTrackpadRelease(Context, Context->TrackpadReportedMode);
        return STATUS_SUCCESS;
    }
    if (features.mode_change_pending) {
        /*
         * Nothing is reported until everything has lifted and the switch
         * takes effect; a contact that touches down meanwhile was never
         * reported down, so it must not be reported lifted (or moving) once
         * the new collection takes over.
         */
        ai_mtp_tracker_suppress(&Context->MtpTracker);
        return STATUS_SUCCESS;
    }
    if (features.input_mode != Context->TrackpadReportedMode) {
        /*
         * The switch took effect with nothing down (or after the release
         * above): the contacts of this frame touched down afterwards and
         * belong to the new collection; only the mouse state starts over.
         */
        AiTrackpadReleaseButton(Context, Context->TrackpadReportedMode);
        ai_mtp_mouse_reset(&Context->MtpMouse);
        Context->TrackpadLastReportEmpty = TRUE;
        Context->TrackpadReportedMode = features.input_mode;
    }

    if (features.input_mode == 3u) {
        /*
         * After a report with no contact down and no button (lifts included)
         * Windows has nothing held: further empty frames are not reported.
         */
        BOOLEAN empty = output.active_count == 0u && !output.button;

        if (empty && output.count == 0u && Context->TrackpadLastReportEmpty)
            return STATUS_SUCCESS;
        protocol_status = ai_mtp_ptp_encode(
            &Context->TrackpadAxisContract, &output,
            AiTrackpadNextScanTime(Context), &features,
            report, sizeof(report), &report_length);
        if (protocol_status == AI_OK && report_length)
            Context->TrackpadLastReportEmpty = empty;
    } else {
        protocol_status = ai_mtp_mouse_encode(
            &Context->MtpMouse, &Context->TrackpadAxisContract, &output,
            &features, report, sizeof(report), &report_length);
    }
    if (protocol_status != AI_OK) {
        AiTrackpadReject(Context, AiTrackpadRejectEncode);
        return STATUS_SUCCESS;
    }
    if (report_length)
        AiTrackpadSubmit(Context, report, report_length);
    return STATUS_SUCCESS;
}

/*
 * The optional typing window (PalmTypingDelayMs): a key usage that was not
 * down in the last keyboard report opens it. Called under the transport lock,
 * like AiTrackpadPipelineProcessMtp, so the tracker sees one order of events.
 */
VOID AiTrackpadPipelineNoteKeyboard(PAI_DEVICE_CONTEXT Context,
                                    const UCHAR *Report, SIZE_T Length)
{
    if (!Context || !Report || !Context->PalmOptions.typing_delay_ms)
        return;
    if (ai_mtp_keyboard_new_key(Context->KeyboardLastKeys, Report, Length))
        ai_mtp_tracker_note_key(&Context->MtpTracker, AiNowMicroseconds() / 1000u);
}

/*
 * Dx: report everything up through the collection in use; tracking restarts
 * at D0. Windows then knows no contact, so the touchpad's feature state must
 * not either: a stale ContactsActive would hold a later input mode switch
 * (and drop every frame) until the first touch after D0 lifts, and a switch
 * still pending from before Dx takes effect now.
 */
VOID AiTrackpadPipelineQuiesce(PAI_DEVICE_CONTEXT Context)
{
    KIRQL old_irql;

    if (!Context)
        return;
    if (AiTrackpadPipelineOpen(Context))
        AiTrackpadRelease(Context, Context->TrackpadReportedMode);
    ai_mtp_tracker_reset(&Context->MtpTracker);
    ai_mtp_mouse_reset(&Context->MtpMouse);
    Context->TrackpadLastReportEmpty = TRUE;
    /* FeatureLock is initialized with the touchpad VHF device. */
    if (Context->TrackpadVhfState == AiVhfRunning) {
        KeAcquireSpinLock(&Context->TrackpadVhf.FeatureLock, &old_irql);
        Context->TrackpadVhf.ContactsActive = FALSE;
        Context->TrackpadVhf.NeutralRequired = FALSE;
        (VOID)ai_ptp_feature_contacts_update(&Context->TrackpadVhf.Features, false);
        KeReleaseSpinLock(&Context->TrackpadVhf.FeatureLock, old_irql);
    }
}

VOID AiTrackpadRecordAxisDiagnostics(PAI_DEVICE_CONTEXT Context)
{
    const struct ai_trackpad_axis_contract *axis =
        &Context->TrackpadAxisContract;

    Context->Diagnostics.TrackpadAxisXValid = axis->x.valid ? TRUE : FALSE;
    Context->Diagnostics.TrackpadAxisYValid = axis->y.valid ? TRUE : FALSE;
    Context->Diagnostics.TrackpadLogicalXMinimum = axis->x.logical_min;
    Context->Diagnostics.TrackpadLogicalXMaximum = axis->x.logical_max;
    Context->Diagnostics.TrackpadLogicalYMinimum = axis->y.logical_min;
    Context->Diagnostics.TrackpadLogicalYMaximum = axis->y.logical_max;
    Context->Diagnostics.TrackpadPhysicalXMinimum = axis->x.physical_min;
    Context->Diagnostics.TrackpadPhysicalXMaximum = axis->x.physical_max;
    Context->Diagnostics.TrackpadPhysicalYMinimum = axis->y.physical_min;
    Context->Diagnostics.TrackpadPhysicalYMaximum = axis->y.physical_max;
    Context->Diagnostics.TrackpadUnit = axis->x.unit;
    Context->Diagnostics.TrackpadUnitExponent = axis->x.unit_exponent;
}
