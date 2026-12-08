#pragma once
/*
 * J613 (M3) MTP trackpad and keyboard reports, as delivered by the m1n1 AVHD
 * device (m1n1_windows/src/hv_dchid.h).
 *
 * The MTP trackpad report (HID input report 0x75) is the J313 SPI trackpad
 * report without its 8-byte SPI mouse prefix: Linux hid-magicmouse.c strips
 * exactly that prefix from SPI reports and hands the rest to the same MTP
 * parser (magicmouse_raw_event_spi -> magicmouse_raw_event_mtp). Re-adding the
 * prefix lets the validated J313 decoder (ai_apple_trackpad_decode) and the
 * Precision Touchpad encoder run unchanged.
 */
#include "apple_trackpad.h"

#define AI_MTP_TRACKPAD_REPORT_ID 0x75u
#define AI_MTP_SPI_PREFIX_SIZE 8u
#define AI_MTP_SPI_REPORT_ID 0x02u
#define AI_MTP_HEADER_SIZE 38u          /* struct tp_header in hid-magicmouse.c */
#define AI_MTP_BUTTON_OFFSET 23u
#define AI_MTP_DIMENSIONS_REPORT_ID 0xd9u
#define AI_MTP_DIMENSIONS_SIZE 16u

/* Rebuild the J313 SPI-framed trackpad report from an MTP 0x75 report. */
enum ai_status ai_mtp_trackpad_to_spi(const uint8_t *mtp, size_t length,
                                      uint8_t *out, size_t capacity,
                                      size_t *out_length);
/* Parse the 16 AVHD dimension bytes (feature report 0xd9 without its ID). */
enum ai_status ai_mtp_dimensions_parse(const uint8_t dims[AI_MTP_DIMENSIONS_SIZE],
                                       struct ai_trackpad_dimensions *out);

/*
 * ---------------------------------------------------------------------------
 * J613 native touch path (AppleMtpInput only; the J313 SPI build keeps
 * ai_apple_trackpad_decode / ai_trackpad_tracker_update).
 *
 * Guest report format (AVHD RX_IFACE 1, unchanged since AVHD VERSION 1):
 * HID input report 0x75 = struct tp_header (38 bytes, num_fingers at 22,
 * buttons at 23) + num_fingers * struct tp_finger (30 bytes), as Linux
 * drivers/hid/hid-magicmouse.c (magicmouse_raw_event_mtp) parses it. m1n1
 * (dchid_mt_sanitize) trims spare finger slots and keeps buttons bit 0 only.
 * Finger offsets below are relative to the start of struct tp_finger.
 * ---------------------------------------------------------------------------
 */
#define AI_MTP_NFINGERS_OFFSET 22u
#define AI_MTP_FINGER_SIZE 30u
#define AI_MTP_MAX_FINGERS 11u          /* DCHID_MT_GUEST_FINGERS in m1n1 */
#define AI_MTP_FINGER_ID 0u             /* contact_separator: constant per contact */
#define AI_MTP_FINGER_HOVER 1u          /* enum tp_hover_state */
#define AI_MTP_FINGER_TYPE 2u           /* 1 thumb, 2-5 fingertips, 7 palm */
#define AI_MTP_FINGER_X 4u
#define AI_MTP_FINGER_Y 6u
#define AI_MTP_FINGER_TOOL_MAJOR 12u    /* signed: contact ellipse major axis, 10 um */
#define AI_MTP_FINGER_TOUCH_MAJOR 18u
#define AI_MTP_FINGER_TOUCH_MINOR 20u

/* hid-magicmouse.c: only TP_HOVER_TOUCH_DOWN..TP_HOVER_LIFTING are touches. */
#define AI_MTP_HOVER_TOUCH_DOWN 3u
#define AI_MTP_HOVER_LIFTING 5u
/*
 * hid-magicmouse.c TP_CONTACT_TYPE_PALM: firmware palm classification. Not a
 * palm on its own any more: it is one of the hand classes below.
 */
#define AI_MTP_CONTACT_TYPE_PALM 7u
/* Controller hand classes (Glass / Aurora Linux MTP palm rule): 6..8 and 12. */
#define AI_MTP_HAND_CLASS_MIN 6u
#define AI_MTP_HAND_CLASS_MAX 8u
#define AI_MTP_HAND_CLASS_ALT 12u
/*
 * Size-based palm rejection. hid-magicmouse reports ABS_MT_TOUCH_MAJOR/MINOR
 * as touch_major/minor << 1, and libinput's "Apple Laptop Touchpad (MTP)"
 * quirk (quirks/50-system-apple.quirks, AttrPalmSizeThreshold=1600) treats a
 * touch above 1600 there as a palm: raw touch_major or touch_minor above 800.
 */
#define AI_MTP_PALM_TOUCH_SIZE 800u
/*
 * Hand-class palm rule ("tool area"), ported from Aurora Silicon Glass
 * (drivers/AppleSpiHid/AppleTrackpadPrecision.c, MIT, unified-windows 7c9db49:
 * hand classes {6, 7, 8, 12}, two consecutive reports, hardware-verified on
 * J516c M3 Max and J813 M5) with the thresholds the Aurora Linux device trees
 * give every MacBook Air pad that has a palm rule (apple,palm-tool-area =
 * <1200 2200> on J415 M2, J713 M4 and J815 M5; binding:
 * apple,dockchannel-hid.yaml). The firmware's palm classes flicker onto real
 * fingers for single reports (J415 traces: class-12 flickers; J813 binding
 * comment), so a class only makes a palm when two consecutive reports carry
 * it with a tool area above AI_MTP_PALM_CLASS_TOOL_MAJOR; any contact above
 * AI_MTP_PALM_TOOL_MAJOR is a palm at once (J415: flat thumbs peak at 1865,
 * resting palms 1438..2562). J613 values are UNVERIFIED on hardware: no J613
 * capture has been classified yet.
 */
#define AI_MTP_PALM_CLASS_TOOL_MAJOR 1200
#define AI_MTP_PALM_TOOL_MAJOR 2200
/*
 * Contact matching cost (squared logical units, ~0.01 mm each) added when the
 * firmware contact id differs: the id decides between candidates less than
 * ~5 mm apart, positions decide everything else (Linux matches by position
 * only, input_mt_assign_slots).
 */
#define AI_MTP_ID_MISMATCH_COST 250000
/*
 * A contact that moved more than this (logical units, ~30 mm) since the last
 * frame and carries another firmware id is a lift plus a new touch.
 */
#define AI_MTP_MAX_JUMP 3000

struct ai_mtp_contact {
    int32_t x;
    int32_t y;
    uint16_t touch_major;
    uint16_t touch_minor;
    int32_t tool_major;      /* signed 16-bit in the record */
    uint8_t fw_id;
    uint8_t type;
    bool palm;               /* palm in this report on its own (size rules) */
    bool hand_class;         /* hand class with tool area past the class threshold */
};

struct ai_mtp_frame {
    bool button;
    uint8_t count;           /* touching contacts in contacts[] */
    uint8_t ignored;         /* finger records skipped (hovering / zero size) */
    struct ai_mtp_contact contacts[AI_MTP_MAX_FINGERS];
};

struct ai_mtp_slot {
    bool active;
    bool admitted;           /* has a Windows contact id (first 5 only) */
    bool unconfident;        /* palm: Confidence stays clear for its lifetime */
    bool hand_class;         /* last report was a hand class (debounce) */
    uint8_t windows_id;
    uint8_t fw_id;
    int32_t x;
    int32_t y;
};

/*
 * Optional palm rules, all OFF by default (Windows' own Settings > Touchpad >
 * "Touchpad sensitivity" already holds back touches while typing, using the
 * Confidence bit this tracker reports). Ported from Aurora Silicon Glass
 * drivers/AppleSpiHid/AppleTrackpadPrecision.c (SPDX MIT, unified-windows
 * ba7ea4b; used by AppleMtpHid 0.2.8+ on J516c / J813): the rules, not the
 * code, reimplemented on this tracker (per slot, no path-ID bitmaps).
 *   typing_delay_ms: each new key press opens a window this long; a contact
 *     that touches down inside it is a palm for its whole life (Glass default
 *     300 ms). 0 = off.
 *   edge_zone_percent: inside that window, a contact in the left or right
 *     strip this wide (percent of the pad width, at most 35) is a palm even
 *     when it was already pointing (Glass default 10). 0 = off; no effect
 *     without typing_delay_ms.
 *   suppress_palm_click: a click that starts while only palms touch is not
 *     reported until the button comes up again.
 * UNVERIFIED on J613: Glass verified these on M3 Max / M5 pads only.
 */
#define AI_MTP_TYPING_DELAY_MAX_MS 2000u
#define AI_MTP_EDGE_ZONE_MAX_PERCENT 35u

struct ai_mtp_palm_options {
    uint16_t typing_delay_ms;
    uint8_t edge_zone_percent;
    bool suppress_palm_click;
};

struct ai_mtp_palm_counters {
    uint32_t typing;          /* contacts made palms by the typing window */
    uint32_t edge;            /* pointing contacts made palms in an edge strip */
    uint32_t clicks;          /* clicks held back (only palms down) */
};

struct ai_mtp_tracker {
    struct ai_mtp_slot slots[AI_MTP_MAX_FINGERS];
    /* kept by ai_mtp_tracker_reset */
    struct ai_mtp_palm_options options;
    bool edge_valid;
    int32_t edge_left;        /* x below this is the left strip */
    int32_t edge_right;       /* x above this is the right strip */
    struct ai_mtp_palm_counters counters;
    /* cleared by ai_mtp_tracker_reset */
    bool key_seen;
    uint64_t last_key_ms;
    bool button_down;         /* physical button in the last frame */
    bool button_held_back;    /* this press started with only palms down */
};

struct ai_mtp_out_contact {
    bool tip;
    bool confident;
    uint8_t id;
    int32_t x;
    int32_t y;
};

struct ai_mtp_out_frame {
    bool button;
    uint8_t count;           /* contacts[] entries, lifted ones included */
    uint8_t active_count;    /* tip set */
    uint8_t confident_count; /* tip and Confidence set */
    uint8_t suppressed_count;
    struct ai_mtp_out_contact contacts[AI_PTP_MAX_CONTACTS];
};

/* Decode an MTP 0x75 report (header + n * 30); contacts Linux skips are skipped. */
enum ai_status ai_mtp_touch_decode(const uint8_t *report, size_t length,
                                   struct ai_mtp_frame *out);
/*
 * Track contacts across frames. Windows contact ids 0..4 stay constant for a
 * contact's lifetime; a contact that ends is reported once with tip clear;
 * contacts beyond the fifth are suppressed for their whole lifetime; a palm
 * keeps Confidence clear until it lifts (Microsoft "Windows Precision
 * Touchpad Collection": Contact ID, Confidence, Device Capabilities).
 */
enum ai_status ai_mtp_tracker_update(struct ai_mtp_tracker *tracker,
                                     const struct ai_mtp_frame *frame,
                                     struct ai_mtp_out_frame *out);
/*
 * Same, with the time (any monotonic millisecond clock, the one given to
 * ai_mtp_tracker_note_key) for the typing window. ai_mtp_tracker_update has
 * no clock and never applies the typing window or the edge strips.
 */
enum ai_status ai_mtp_tracker_update_at(struct ai_mtp_tracker *tracker,
                                        const struct ai_mtp_frame *frame,
                                        uint64_t now_ms,
                                        struct ai_mtp_out_frame *out);
/*
 * Set the optional palm rules (clamped to the maxima above). axes gives the
 * pad's x range for the edge strips; without valid axes the strips are off.
 */
void ai_mtp_tracker_configure(struct ai_mtp_tracker *tracker,
                              const struct ai_mtp_palm_options *options,
                              const struct ai_trackpad_axis_contract *axes);
/* A new key press at now_ms (ai_mtp_keyboard_new_key). */
void ai_mtp_tracker_note_key(struct ai_mtp_tracker *tracker, uint64_t now_ms);
/*
 * Keyboard report 1 of the AVHD guest keyboard (id, modifiers, reserved, six
 * key usages, vendor byte): true when a key usage is down that was not down
 * in the last report (last[6], updated). Modifiers alone, released keys and
 * the rollover error report (usage 1 in every slot) are no new key press
 * (Glass AppleKeyboardDetectNewKeyPress rule).
 */
bool ai_mtp_keyboard_new_key(uint8_t last[6], const uint8_t *report, size_t length);

/* Frame that reports every admitted contact as lifted (input mode switch, Dx). */
void ai_mtp_tracker_release(const struct ai_mtp_tracker *tracker,
                            struct ai_mtp_out_frame *out);
void ai_mtp_tracker_reset(struct ai_mtp_tracker *tracker);
/*
 * Keep the contacts that are down out of all later reports until they lift
 * (after ai_mtp_tracker_release for an input mode switch: Microsoft
 * "Configuration Collection", the new collection only reports contacts that
 * touch down after the switch).
 */
void ai_mtp_tracker_suppress(struct ai_mtp_tracker *tracker);

/*
 * Precision Touchpad input report 1 (same 35-byte layout as J313, descriptor
 * in apple_mtp_ptp_descriptor.h) with the Confidence bit from the tracker.
 * *length is 0 when the selected input (selective reporting) has nothing.
 */
enum ai_status ai_mtp_ptp_encode(const struct ai_trackpad_axis_contract *axes,
                                 const struct ai_mtp_out_frame *frame,
                                 uint16_t scan_time_100us,
                                 const struct ai_ptp_feature_state *features,
                                 uint8_t *report, size_t capacity, size_t *length);

/*
 * Mouse collection (input mode 0: Microsoft "Mouse Collection", used until
 * the host switches the touchpad to mode 3, e.g. WinPE or a failed PTP
 * stack): report 6 = buttons (3 bits + 5 pad), X, Y, wheel, AC Pan (int8).
 * One confident finger moves the pointer, two scroll; a click with two
 * fingers down is a right click.
 */
#define AI_MTP_MOUSE_REPORT_ID 6u
#define AI_MTP_MOUSE_REPORT_SIZE 6u
#define AI_MTP_MOUSE_COUNTS_PER_INCH 400
#define AI_MTP_SCROLL_HUNDREDTHS_INCH 6   /* one wheel detent per 0.06 in (~1.5 mm) */

struct ai_mtp_mouse_state {
    bool tracking;
    uint8_t tracked_id;
    uint8_t tracked_count;
    int32_t last_x;
    int32_t last_y;
    int32_t residual_x;      /* motion below one count, scaled */
    int32_t residual_y;
    int32_t scroll_x;
    int32_t scroll_y;
    uint8_t buttons;         /* last reported */
};

void ai_mtp_mouse_reset(struct ai_mtp_mouse_state *state);
enum ai_status ai_mtp_mouse_encode(struct ai_mtp_mouse_state *state,
                                   const struct ai_trackpad_axis_contract *axes,
                                   const struct ai_mtp_out_frame *frame,
                                   const struct ai_ptp_feature_state *features,
                                   uint8_t *report, size_t capacity, size_t *length);
/* All buttons up, no motion (input mode switch away from the mouse collection). */
enum ai_status ai_mtp_mouse_encode_release(struct ai_mtp_mouse_state *state,
                                           uint8_t *report, size_t capacity,
                                           size_t *length);
