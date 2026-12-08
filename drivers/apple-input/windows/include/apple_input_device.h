#pragma once

#include <ntddk.h>
#include <wdf.h>
#include <vhf.h>

#include "apple_input_hw.h"
#include "apple_input_ioctl.h"
#include "apple_precision_touchpad_descriptor.h"
#include "apple_spihid.h"
#ifndef AI_ENABLE_TRACKPAD_CAPTURE
#define AI_ENABLE_TRACKPAD_CAPTURE 0
#endif
#if AI_ENABLE_TRACKPAD_CAPTURE
#include "apple_input_capture.h"
#endif
/*
 * AI_J613_AVHD: the AppleMtpInput (J613, m1n1 AVHD) build. Its trackpad
 * reports through the version 2 descriptor (Precision Touchpad + mouse
 * collection), its VHF devices live as long as the WDF device, and the
 * keyboard takes LED output reports. The J313 build is unchanged without it.
 */
#ifdef AI_J613_AVHD
#include "apple_mtp_ptp_descriptor.h"
#endif

enum AI_VHF_STATE {
    AiVhfAbsent,
    AiVhfDescriptorsReady,
    AiVhfStarting,
    AiVhfRunning,
    AiVhfStopping,
};

typedef struct _AI_TRACKPAD_VHF_STATE {
    VHFHANDLE Handle;
    BOOLEAN Running;
    KSPIN_LOCK FeatureLock;
    struct ai_ptp_feature_state Features;
    BOOLEAN ContactsActive;
    BOOLEAN NeutralRequired;
#ifdef AI_J613_AVHD
    UCHAR ReportDescriptor[AI_MTP_PTP_DESCRIPTOR_SIZE];
#else
    UCHAR ReportDescriptor[AI_PTP_DESCRIPTOR_SIZE];
#endif
} AI_TRACKPAD_VHF_STATE, *PAI_TRACKPAD_VHF_STATE;

typedef struct _AI_DEVICE_CONTEXT {
    WDFDEVICE Device;
    WDFWAITLOCK TransportLock;
    WDFWAITLOCK FrontendLock;
#if AI_ENABLE_TRACKPAD_CAPTURE
    WDFWAITLOCK CaptureLock;
#endif
    VHFHANDLE KeyboardVhf;
    enum AI_VHF_STATE KeyboardVhfState;
    AI_TRACKPAD_VHF_STATE TrackpadVhf;
    enum AI_VHF_STATE TrackpadVhfState;
    struct ai_trackpad_axis_contract TrackpadAxisContract;
    PHYSICAL_ADDRESS MemoryBase[3];
    ULONG MemoryLength[3];
    ULONG InterruptVector;
    PUCHAR SpiRegisters;
    PUCHAR ApGpioRegisters;
    PUCHAR NubGpioRegisters;
    PUCHAR AvhdRegisters;     /* J613: m1n1 AVHD page (transport_avhd.c) */
    WDFINTERRUPT Interrupt;
    WDFTIMER TrackpadInitTimer;
    WDFQUEUE DiagnosticQueue;
    struct ai_transport_queue TransportQueue;
    struct ai_discovery Discovery;
    struct ai_trackpad_init TrackpadInit;
    struct ai_trackpad_tracker TrackpadTracker;
    struct ai_reassembler Reassembler;
    struct ai_descriptor_store Descriptors;
    struct ai_hid_input_contract KeyboardInputContract;
    AI_DIAGNOSTIC_SNAPSHOT_V4 Diagnostics;
#if AI_ENABLE_TRACKPAD_CAPTURE
    AI_TRACKPAD_CAPTURE_BLOB TrackpadCapture;
#endif
    UCHAR ReceivePacket[AI_PACKET_SIZE];
    UCHAR TransmitPacket[AI_PACKET_SIZE];
    UCHAR ZeroTransmit[AI_PACKET_SIZE];
    UCHAR StatusBytes[AI_SPI_WRITE_STATUS_SIZE];
    UCHAR MessageId;
    USHORT TrackpadScanTime100us;
    ULONG TrackpadConsecutiveSubmissionFailures;
    BOOLEAN ResourcesValidated;
    BOOLEAN HardwareStarted;
    BOOLEAN Stopping;
    BOOLEAN TransportOnly;
    BOOLEAN PublishKeyboard;
    BOOLEAN PublishTrackpad;
    BOOLEAN TrackpadPublicationFailed;
    /* J613 AVHD only (device_avhd.c / transport_avhd.c). */
    ULONG AvhdStartFlags;       /* AI_AVHD_START_FLAG_*: NO_INTERRUPT => poll */
#ifdef AI_J613_AVHD
    /* Guards AvhdRegisters against unmapping for the VHF LED callback. */
    KSPIN_LOCK AvhdRegisterLock;
    ULONG AvhdVersion;
    UCHAR KeyboardLeds;           /* last LED output report byte from Windows */
    BOOLEAN KeyboardPublicationFailed;
    BOOLEAN TrackpadLastReportEmpty;
    UCHAR TrackpadReportedMode;   /* collection the last report went to */
    /* last touchpad report 1 Windows accepted (trackpad_pipeline.c) */
    BOOLEAN TrackpadLastPtpValid;
    UCHAR TrackpadLastPtpReport[AI_PTP_INPUT_REPORT_SIZE];
    ULONG KeyboardVhfFailures;
    ULONG TrackpadVhfFailures;
    ULONGLONG KeyboardVhfRetryMs;
    ULONGLONG TrackpadVhfRetryMs;
    ULONGLONG TransportStartMs;
    ULONG StaleReportsDiscarded;
    struct ai_mtp_tracker MtpTracker;
    struct ai_mtp_mouse_state MtpMouse;
    /* optional palm rules (registry Parameters, all off by default) */
    struct ai_mtp_palm_options PalmOptions;
    UCHAR KeyboardLastKeys[6];    /* new key press detection (typing window) */
#endif
} AI_DEVICE_CONTEXT, *PAI_DEVICE_CONTEXT;

WDF_DECLARE_CONTEXT_TYPE_WITH_NAME(AI_DEVICE_CONTEXT, AiGetDeviceContext)

DRIVER_INITIALIZE DriverEntry;
EVT_WDF_DRIVER_DEVICE_ADD AppleInputEvtDeviceAdd;
EVT_WDF_DEVICE_PREPARE_HARDWARE AppleInputEvtDevicePrepareHardware;
EVT_WDF_DEVICE_RELEASE_HARDWARE AppleInputEvtDeviceReleaseHardware;
EVT_WDF_DEVICE_D0_ENTRY AppleInputEvtDeviceD0Entry;
EVT_WDF_DEVICE_D0_ENTRY_POST_INTERRUPTS_ENABLED
    AppleInputEvtDeviceD0EntryPostInterruptsEnabled;
EVT_WDF_DEVICE_D0_EXIT_PRE_INTERRUPTS_DISABLED
    AppleInputEvtDeviceD0ExitPreInterruptsDisabled;
EVT_WDF_INTERRUPT_ISR AiInputInterruptIsr;
EVT_WDF_INTERRUPT_WORKITEM AiTransportWorker;
EVT_WDF_TIMER AiTrackpadInitTimer;
EVT_WDF_IO_QUEUE_IO_DEVICE_CONTROL AiDiagnosticsEvtIoDeviceControl;

NTSTATUS AppleInputCreateDevice(WDFDRIVER Driver, PWDFDEVICE_INIT DeviceInit);
NTSTATUS AiDeviceParseResources(WDFCMRESLIST Raw, WDFCMRESLIST Translated,
                                PAI_DEVICE_CONTEXT Context);
NTSTATUS AiSpiValidateReadOnly(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiGpioValidateReadOnly(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiSpiInitialize(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiSpiTransfer(PAI_DEVICE_CONTEXT Context, const UCHAR *Tx, UCHAR *Rx,
                       SIZE_T Length, ULONGLONG DeadlineQpc);
NTSTATUS AiSpiWritePacketReadStatus(PAI_DEVICE_CONTEXT Context,
                                    const UCHAR Packet[AI_PACKET_SIZE],
                                    UCHAR Status[AI_SPI_WRITE_STATUS_SIZE],
                                    ULONGLONG DeadlineQpc);
NTSTATUS AiGpioEnableInputInterrupt(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiGpioResetInputController(PAI_DEVICE_CONTEXT Context);
BOOLEAN AiGpioInputAsserted(PAI_DEVICE_CONTEXT Context);
VOID AiGpioAcknowledge(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiTransportStart(PAI_DEVICE_CONTEXT Context);
VOID AiTransportStop(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiCaptureDiscoveryDescriptor(
    PAI_DEVICE_CONTEXT Context, enum ai_discovery_phase Phase,
    const struct ai_protocol_message *Message);
NTSTATUS AiDiagnosticsInitialize(WDFDEVICE Device, PAI_DEVICE_CONTEXT Context);
VOID AiDiagnosticsRecordHeader(PAI_DEVICE_CONTEXT Context,
                               const struct ai_packet_view *Packet,
                               enum ai_status Result);
VOID AiDiagnosticsRecordMessage(PAI_DEVICE_CONTEXT Context,
                                const struct ai_protocol_message *Message);
VOID AiDiagnosticsRecordDescriptor(
    PAI_DEVICE_CONTEXT Context, const struct ai_descriptor_slot *Descriptor);
VOID AiDiagnosticsPublish(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiKeyboardVhfStart(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiKeyboardVhfSubmit(PAI_DEVICE_CONTEXT Context,
                             const UCHAR *Report, SIZE_T Length);
VOID AiKeyboardVhfStop(PAI_DEVICE_CONTEXT Context);
EVT_VHF_ASYNC_OPERATION AiTrackpadVhfGetFeature;
EVT_VHF_ASYNC_OPERATION AiTrackpadVhfSetFeature;
NTSTATUS AiTrackpadVhfStart(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiTrackpadVhfSubmit(PAI_DEVICE_CONTEXT Context,
                             const UCHAR *Report, SIZE_T Length);
VOID AiTrackpadVhfStop(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiTrackpadPipelineProcess(PAI_DEVICE_CONTEXT Context,
                                   const UCHAR *Payload, SIZE_T Length);
VOID AiTrackpadRecordAxisDiagnostics(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiVhfFrontendStart(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiVhfFrontendSubmitKeyboard(PAI_DEVICE_CONTEXT Context,
                                     const UCHAR *Report, SIZE_T Length);
NTSTATUS AiVhfFrontendSubmitTrackpad(PAI_DEVICE_CONTEXT Context,
                                     const UCHAR *Report, SIZE_T Length);
VOID AiVhfFrontendStop(PAI_DEVICE_CONTEXT Context);
VOID AiVhfFrontendStopTrackpad(PAI_DEVICE_CONTEXT Context);
#ifdef AI_J613_AVHD
EVT_WDF_OBJECT_CONTEXT_CLEANUP AiAvhdEvtDeviceCleanup;
EVT_VHF_ASYNC_OPERATION AiKeyboardVhfWriteReport;
/* Create whatever VHF device is due (bounded retries with back-off). */
NTSTATUS AiVhfFrontendPublish(PAI_DEVICE_CONTEXT Context, ULONGLONG NowMs);
/* Dx: report every key, contact and button up; the VHF devices stay. */
VOID AiVhfFrontendQuiesce(PAI_DEVICE_CONTEXT Context);
NTSTATUS AiTrackpadPipelineProcessMtp(PAI_DEVICE_CONTEXT Context,
                                      const UCHAR *Report, SIZE_T Length);
VOID AiTrackpadPipelineQuiesce(PAI_DEVICE_CONTEXT Context);
/* An accepted keyboard report: opens the typing window on a new key press. */
VOID AiTrackpadPipelineNoteKeyboard(PAI_DEVICE_CONTEXT Context,
                                    const UCHAR *Report, SIZE_T Length);
/* Forward the keyboard LED byte to m1n1 (AVHD VERSION 2+); any IRQL <= DISPATCH. */
VOID AiAvhdWriteKeyboardLeds(PAI_DEVICE_CONTEXT Context, UCHAR Leds);
#endif
#if AI_ENABLE_TRACKPAD_CAPTURE
NTSTATUS AiTrackpadCaptureInitialize(WDFDEVICE Device,
                                     PAI_DEVICE_CONTEXT Context);
VOID AiTrackpadCaptureCancel(PAI_DEVICE_CONTEXT Context);
VOID AiTrackpadCaptureRecord(PAI_DEVICE_CONTEXT Context, UCHAR Device,
                             const UCHAR *Report, SIZE_T Length);
BOOLEAN AiTrackpadCaptureIoctl(PAI_DEVICE_CONTEXT Context,
                               WDFREQUEST Request, ULONG IoControlCode);
#endif
