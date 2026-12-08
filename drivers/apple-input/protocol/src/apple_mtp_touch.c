/*
 * J613 touch path: MTP 0x75 report -> contacts -> tracked Windows contacts ->
 * Precision Touchpad report 1 or mouse report 6 (apple_mtp.h).
 *
 * Contact rules follow Linux hid-magicmouse.c (magicmouse_raw_event_mtp: skip
 * touch_major == 0 and hover states outside TOUCH_DOWN..LIFTING), libinput's
 * MTP palm size quirk and the hand-class palm rule of Aurora Silicon Glass /
 * Aurora Linux (apple_mtp.h, AI_MTP_PALM_CLASS_TOOL_MAJOR). Windows rules follow the
 * Microsoft "Windows Precision Touchpad Collection" page: contact ids stay
 * constant for a contact's lifetime, at most Contact Count Maximum (5)
 * contacts, later contacts are suppressed for their lifetime, a contact once
 * found unintentional keeps Confidence clear in all later reports.
 *
 * Optional palm rules (typing window, edge strips, palm-only click; all off
 * unless ai_mtp_tracker_configure turns them on): the rules of Aurora Silicon
 * Glass drivers/AppleSpiHid/AppleTrackpadPrecision.c (SPDX MIT, unified-windows
 * ba7ea4b), reimplemented here; no Glass code is copied.
 */
#include "apple_mtp.h"

typedef signed long long ai_mtp_cost_t;

#define AI_MTP_COST_MAX ((ai_mtp_cost_t)0x00ffffffffffffffLL)

static uint16_t mtp_le16(const uint8_t *bytes)
{
    return (uint16_t)(bytes[0] | (uint16_t)(bytes[1] << 8));
}

static int32_t mtp_le_i16(const uint8_t *bytes)
{
    uint16_t value = mtp_le16(bytes);

    if ((value & 0x8000u) != 0u)
        return (int32_t)value - 0x10000;
    return (int32_t)value;
}

static void mtp_put_le16(uint8_t *bytes, uint16_t value)
{
    bytes[0] = (uint8_t)value;
    bytes[1] = (uint8_t)(value >> 8);
}

/* Controller hand classes 6..8 and 12 (palm type 7 among them); 10 is a finger. */
static bool mtp_hand_class(uint8_t type)
{
    return (type >= AI_MTP_HAND_CLASS_MIN && type <= AI_MTP_HAND_CLASS_MAX) ||
        type == AI_MTP_HAND_CLASS_ALT;
}

enum ai_status ai_mtp_touch_decode(const uint8_t *report, size_t length,
                                   struct ai_mtp_frame *out)
{
    uint8_t fingers;
    uint8_t index;

    if (!report || !out)
        return AI_ERR_ARGUMENT;
    AI_MEMSET(out, sizeof(*out));
    if (length < AI_MTP_HEADER_SIZE)
        return AI_ERR_LENGTH;
    if (report[0] != AI_MTP_TRACKPAD_REPORT_ID)
        return AI_ERR_PROTOCOL;
    fingers = report[AI_MTP_NFINGERS_OFFSET];
    if (fingers > AI_MTP_MAX_FINGERS ||
        length != AI_MTP_HEADER_SIZE + (size_t)fingers * AI_MTP_FINGER_SIZE)
        return AI_ERR_LENGTH;

    out->button = (report[AI_MTP_BUTTON_OFFSET] & 1u) != 0u;
    for (index = 0; index < fingers; ++index) {
        const uint8_t *finger = report + AI_MTP_HEADER_SIZE +
            (size_t)index * AI_MTP_FINGER_SIZE;
        uint8_t hover = finger[AI_MTP_FINGER_HOVER];
        struct ai_mtp_contact *contact;

        if (mtp_le16(finger + AI_MTP_FINGER_TOUCH_MAJOR) == 0u ||
            hover < AI_MTP_HOVER_TOUCH_DOWN || hover > AI_MTP_HOVER_LIFTING) {
            ++out->ignored;
            continue;
        }
        contact = &out->contacts[out->count++];
        contact->x = mtp_le_i16(finger + AI_MTP_FINGER_X);
        contact->y = mtp_le_i16(finger + AI_MTP_FINGER_Y);
        contact->touch_major = mtp_le16(finger + AI_MTP_FINGER_TOUCH_MAJOR);
        contact->touch_minor = mtp_le16(finger + AI_MTP_FINGER_TOUCH_MINOR);
        contact->tool_major = mtp_le_i16(finger + AI_MTP_FINGER_TOOL_MAJOR);
        contact->fw_id = finger[AI_MTP_FINGER_ID];
        contact->type = finger[AI_MTP_FINGER_TYPE];
        contact->palm = contact->tool_major > AI_MTP_PALM_TOOL_MAJOR ||
            contact->touch_major > AI_MTP_PALM_TOUCH_SIZE ||
            contact->touch_minor > AI_MTP_PALM_TOUCH_SIZE;
        contact->hand_class = mtp_hand_class(contact->type) &&
            contact->tool_major > AI_MTP_PALM_CLASS_TOOL_MAJOR;
    }
    return AI_OK;
}

static ai_mtp_cost_t mtp_cost(const struct ai_mtp_slot *slot,
                              const struct ai_mtp_contact *contact)
{
    ai_mtp_cost_t dx = (ai_mtp_cost_t)slot->x - contact->x;
    ai_mtp_cost_t dy = (ai_mtp_cost_t)slot->y - contact->y;

    /* |dx|, |dy| < 2^17 (16-bit coordinates): no overflow. */
    return dx * dx + dy * dy +
        (slot->fw_id != contact->fw_id ? AI_MTP_ID_MISMATCH_COST : 0);
}

/*
 * Minimum-cost assignment (Hungarian algorithm, rows <= columns) on at most
 * 11 x 11 entries; row_to_column[r] gets the column of row r.
 */
static void mtp_assign(ai_mtp_cost_t cost[AI_MTP_MAX_FINGERS][AI_MTP_MAX_FINGERS],
                       uint8_t rows, uint8_t columns,
                       int8_t row_to_column[AI_MTP_MAX_FINGERS])
{
    ai_mtp_cost_t u[AI_MTP_MAX_FINGERS + 1u];
    ai_mtp_cost_t v[AI_MTP_MAX_FINGERS + 1u];
    ai_mtp_cost_t minv[AI_MTP_MAX_FINGERS + 1u];
    uint8_t p[AI_MTP_MAX_FINGERS + 1u];
    uint8_t way[AI_MTP_MAX_FINGERS + 1u];
    bool used[AI_MTP_MAX_FINGERS + 1u];
    uint8_t i;
    uint8_t j;

    AI_MEMSET(u, sizeof(u));
    AI_MEMSET(v, sizeof(v));
    AI_MEMSET(p, sizeof(p));
    AI_MEMSET(way, sizeof(way));
    for (i = 0; i < AI_MTP_MAX_FINGERS; ++i)
        row_to_column[i] = -1;

    for (i = 1; i <= rows; ++i) {
        uint8_t j0 = 0;

        p[0] = i;
        for (j = 0; j <= columns; ++j) {
            minv[j] = AI_MTP_COST_MAX;
            used[j] = false;
        }
        do {
            uint8_t i0 = p[j0];
            uint8_t j1 = 0;
            ai_mtp_cost_t delta = AI_MTP_COST_MAX;

            used[j0] = true;
            for (j = 1; j <= columns; ++j) {
                ai_mtp_cost_t current;

                if (used[j])
                    continue;
                current = cost[i0 - 1u][j - 1u] - u[i0] - v[j];
                if (current < minv[j]) {
                    minv[j] = current;
                    way[j] = j0;
                }
                if (j1 == 0u || minv[j] < delta) {
                    delta = minv[j];
                    j1 = j;
                }
            }
            for (j = 0; j <= columns; ++j) {
                if (used[j]) {
                    u[p[j]] += delta;
                    v[j] -= delta;
                } else {
                    minv[j] -= delta;
                }
            }
            j0 = j1;
        } while (p[j0] != 0u);
        do {
            uint8_t j1 = way[j0];

            p[j0] = p[j1];
            j0 = j1;
        } while (j0 != 0u);
    }
    for (j = 1; j <= columns; ++j) {
        if (p[j] != 0u)
            row_to_column[p[j] - 1u] = (int8_t)(j - 1u);
    }
}

static void mtp_append(struct ai_mtp_out_frame *out, const struct ai_mtp_slot *slot,
                       bool tip)
{
    struct ai_mtp_out_contact *contact;

    if (out->count >= AI_PTP_MAX_CONTACTS)
        return;
    contact = &out->contacts[out->count++];
    contact->tip = tip;
    contact->confident = !slot->unconfident;
    contact->id = slot->windows_id;
    contact->x = slot->x;
    contact->y = slot->y;
    if (tip) {
        ++out->active_count;
        if (contact->confident)
            ++out->confident_count;
    }
}

static void mtp_sort(struct ai_mtp_out_frame *out)
{
    uint8_t i;

    for (i = 1; i < out->count; ++i) {
        struct ai_mtp_out_contact value = out->contacts[i];
        uint8_t j = i;

        while (j > 0u && out->contacts[j - 1u].id > value.id) {
            out->contacts[j] = out->contacts[j - 1u];
            --j;
        }
        out->contacts[j] = value;
    }
}

void ai_mtp_tracker_reset(struct ai_mtp_tracker *tracker)
{
    if (!tracker)
        return;
    /* contacts, the typing window and the button go; the configuration stays */
    AI_MEMSET(tracker->slots, sizeof(tracker->slots));
    tracker->key_seen = false;
    tracker->last_key_ms = 0;
    tracker->button_down = false;
    tracker->button_held_back = false;
}

void ai_mtp_tracker_configure(struct ai_mtp_tracker *tracker,
                              const struct ai_mtp_palm_options *options,
                              const struct ai_trackpad_axis_contract *axes)
{
    long long span;
    long long margin;

    if (!tracker)
        return;
    AI_MEMSET(&tracker->options, sizeof(tracker->options));
    tracker->edge_valid = false;
    tracker->edge_left = 0;
    tracker->edge_right = 0;
    if (!options)
        return;
    tracker->options.typing_delay_ms =
        options->typing_delay_ms > AI_MTP_TYPING_DELAY_MAX_MS ?
        (uint16_t)AI_MTP_TYPING_DELAY_MAX_MS : options->typing_delay_ms;
    tracker->options.edge_zone_percent =
        options->edge_zone_percent > AI_MTP_EDGE_ZONE_MAX_PERCENT ?
        (uint8_t)AI_MTP_EDGE_ZONE_MAX_PERCENT : options->edge_zone_percent;
    tracker->options.suppress_palm_click = options->suppress_palm_click;
    if (tracker->options.edge_zone_percent == 0u || !axes || !axes->valid ||
        !axes->x.valid || axes->x.logical_min >= axes->x.logical_max)
        return;
    span = (long long)axes->x.logical_max - axes->x.logical_min;
    margin = span * tracker->options.edge_zone_percent / 100;
    tracker->edge_left = (int32_t)(axes->x.logical_min + margin);
    tracker->edge_right = (int32_t)(axes->x.logical_max - margin);
    tracker->edge_valid = true;
}

void ai_mtp_tracker_note_key(struct ai_mtp_tracker *tracker, uint64_t now_ms)
{
    if (!tracker)
        return;
    tracker->key_seen = true;
    tracker->last_key_ms = now_ms;
}

bool ai_mtp_keyboard_new_key(uint8_t last[6], const uint8_t *report, size_t length)
{
    bool found_new = false;
    uint8_t i;
    uint8_t j;

    if (!last || !report || length < 9u || report[0] != 1u)
        return false;
    /* rollover error (usage 1 in the key slots): keep the last state */
    if (report[3] == 1u && report[4] == 1u && report[5] == 1u && report[6] == 1u)
        return false;
    for (i = 0; i < 6u && !found_new; ++i) {
        uint8_t key = report[3u + i];
        bool seen = false;

        if (key <= 1u)
            continue;
        for (j = 0; j < 6u; ++j) {
            if (last[j] == key)
                seen = true;
        }
        if (!seen)
            found_new = true;
    }
    for (i = 0; i < 6u; ++i)
        last[i] = report[3u + i];
    return found_new;
}

static bool mtp_typing(const struct ai_mtp_tracker *tracker, uint64_t now_ms)
{
    return tracker->options.typing_delay_ms != 0u && tracker->key_seen &&
        now_ms >= tracker->last_key_ms &&
        now_ms - tracker->last_key_ms < tracker->options.typing_delay_ms;
}

static bool mtp_in_edge(const struct ai_mtp_tracker *tracker, int32_t x)
{
    return tracker->edge_valid && (x < tracker->edge_left || x > tracker->edge_right);
}

void ai_mtp_tracker_suppress(struct ai_mtp_tracker *tracker)
{
    uint8_t index;

    if (!tracker)
        return;
    for (index = 0; index < AI_MTP_MAX_FINGERS; ++index) {
        tracker->slots[index].admitted = false;
        tracker->slots[index].windows_id = 0;
    }
}

void ai_mtp_tracker_release(const struct ai_mtp_tracker *tracker,
                            struct ai_mtp_out_frame *out)
{
    uint8_t index;

    if (!out)
        return;
    AI_MEMSET(out, sizeof(*out));
    if (!tracker)
        return;
    for (index = 0; index < AI_MTP_MAX_FINGERS; ++index) {
        const struct ai_mtp_slot *slot = &tracker->slots[index];

        if (slot->active && slot->admitted)
            mtp_append(out, slot, false);
    }
    mtp_sort(out);
}

static enum ai_status mtp_tracker_update(struct ai_mtp_tracker *tracker,
                                        const struct ai_mtp_frame *frame,
                                        bool clocked, uint64_t now_ms,
                                        struct ai_mtp_out_frame *out);

enum ai_status ai_mtp_tracker_update(struct ai_mtp_tracker *tracker,
                                     const struct ai_mtp_frame *frame,
                                     struct ai_mtp_out_frame *out)
{
    return mtp_tracker_update(tracker, frame, false, 0, out);
}

enum ai_status ai_mtp_tracker_update_at(struct ai_mtp_tracker *tracker,
                                        const struct ai_mtp_frame *frame,
                                        uint64_t now_ms,
                                        struct ai_mtp_out_frame *out)
{
    return mtp_tracker_update(tracker, frame, true, now_ms, out);
}

static enum ai_status mtp_tracker_update(struct ai_mtp_tracker *tracker,
                                        const struct ai_mtp_frame *frame,
                                        bool clocked, uint64_t now_ms,
                                        struct ai_mtp_out_frame *out)
{
    ai_mtp_cost_t cost[AI_MTP_MAX_FINGERS][AI_MTP_MAX_FINGERS];
    uint8_t old_slots[AI_MTP_MAX_FINGERS];
    int8_t row_to_column[AI_MTP_MAX_FINGERS];
    int8_t old_to_new[AI_MTP_MAX_FINGERS];
    bool new_matched[AI_MTP_MAX_FINGERS];
    bool id_free[AI_PTP_MAX_CONTACTS];
    uint8_t old_count = 0;
    uint8_t palms = 0;
    uint8_t fingers = 0;
    bool typing;
    bool rows_are_old;
    uint8_t rows;
    uint8_t columns;
    uint8_t index;

    if (!tracker || !frame || !out)
        return AI_ERR_ARGUMENT;
    AI_MEMSET(out, sizeof(*out));
    if (frame->count > AI_MTP_MAX_FINGERS)
        return AI_ERR_LENGTH;
    typing = clocked && mtp_typing(tracker, now_ms);

    for (index = 0; index < AI_PTP_MAX_CONTACTS; ++index)
        id_free[index] = true;
    for (index = 0; index < AI_MTP_MAX_FINGERS; ++index) {
        old_to_new[index] = -1;
        new_matched[index] = false;
        if (tracker->slots[index].active) {
            old_slots[old_count++] = index;
            /* an id lifted in this frame is not reused in the same frame */
            if (tracker->slots[index].admitted &&
                tracker->slots[index].windows_id < AI_PTP_MAX_CONTACTS)
                id_free[tracker->slots[index].windows_id] = false;
        }
    }

    rows_are_old = old_count <= frame->count;
    rows = rows_are_old ? old_count : frame->count;
    columns = rows_are_old ? frame->count : old_count;
    for (index = 0; index < rows; ++index) {
        uint8_t column;

        for (column = 0; column < columns; ++column) {
            uint8_t old_index = rows_are_old ? index : column;
            uint8_t new_index = rows_are_old ? column : index;

            cost[index][column] = mtp_cost(&tracker->slots[old_slots[old_index]],
                                           &frame->contacts[new_index]);
        }
    }
    mtp_assign(cost, rows, columns, row_to_column);
    for (index = 0; index < rows; ++index) {
        int8_t column = row_to_column[index];

        uint8_t old_index;
        uint8_t new_index;

        if (column < 0)
            continue;
        old_index = rows_are_old ? index : (uint8_t)column;
        new_index = rows_are_old ? (uint8_t)column : index;
        /* a far jump under another firmware id is a lift plus a new touch */
        if (tracker->slots[old_slots[old_index]].fw_id !=
                frame->contacts[new_index].fw_id &&
            mtp_cost(&tracker->slots[old_slots[old_index]],
                     &frame->contacts[new_index]) >
            AI_MTP_ID_MISMATCH_COST + (ai_mtp_cost_t)AI_MTP_MAX_JUMP * AI_MTP_MAX_JUMP)
            continue;
        if (rows_are_old) {
            old_to_new[index] = column;
            new_matched[(uint8_t)column] = true;
        } else {
            old_to_new[(uint8_t)column] = (int8_t)index;
            new_matched[index] = true;
        }
    }

    for (index = 0; index < old_count; ++index) {
        struct ai_mtp_slot *slot = &tracker->slots[old_slots[index]];

        if (old_to_new[index] >= 0) {
            const struct ai_mtp_contact *contact =
                &frame->contacts[(uint8_t)old_to_new[index]];

            slot->x = contact->x;
            slot->y = contact->y;
            slot->fw_id = contact->fw_id;
            if (contact->palm || (contact->hand_class && slot->hand_class))
                slot->unconfident = true;
            /* while typing, a pointing contact in an edge strip turns palm */
            if (!slot->unconfident && typing && mtp_in_edge(tracker, contact->x)) {
                slot->unconfident = true;
                ++tracker->counters.edge;
            }
            slot->hand_class = contact->hand_class;
            if (slot->admitted)
                mtp_append(out, slot, true);
        } else {
            if (slot->admitted)
                mtp_append(out, slot, false);
            AI_MEMSET(slot, sizeof(*slot));
        }
    }

    for (index = 0; index < frame->count; ++index) {
        const struct ai_mtp_contact *contact = &frame->contacts[index];
        struct ai_mtp_slot *slot = NULL;
        uint8_t slot_index;
        uint8_t id;

        if (new_matched[index])
            continue;
        for (slot_index = 0; slot_index < AI_MTP_MAX_FINGERS; ++slot_index) {
            if (!tracker->slots[slot_index].active) {
                slot = &tracker->slots[slot_index];
                break;
            }
        }
        if (!slot)
            return AI_ERR_PROTOCOL;
        AI_MEMSET(slot, sizeof(*slot));
        slot->active = true;
        slot->x = contact->x;
        slot->y = contact->y;
        slot->fw_id = contact->fw_id;
        slot->unconfident = contact->palm;
        /* a touch that starts inside the typing window is a palm */
        if (!slot->unconfident && typing) {
            slot->unconfident = true;
            ++tracker->counters.typing;
        }
        slot->hand_class = contact->hand_class;
        for (id = 0; id < AI_PTP_MAX_CONTACTS; ++id) {
            if (id_free[id]) {
                id_free[id] = false;
                slot->admitted = true;
                slot->windows_id = id;
                mtp_append(out, slot, true);
                break;
            }
        }
    }

    for (index = 0; index < AI_MTP_MAX_FINGERS; ++index) {
        const struct ai_mtp_slot *slot = &tracker->slots[index];

        if (!slot->active)
            continue;
        if (!slot->admitted)
            ++out->suppressed_count;
        if (slot->unconfident)
            ++palms;
        else
            ++fingers;
    }

    /* a click that starts with only palms down is held back until release */
    if (frame->button) {
        if (!tracker->button_down) {
            tracker->button_down = true;
            tracker->button_held_back = tracker->options.suppress_palm_click &&
                palms != 0u && fingers == 0u;
            if (tracker->button_held_back)
                ++tracker->counters.clicks;
        }
    } else {
        tracker->button_down = false;
        tracker->button_held_back = false;
    }
    out->button = frame->button && !tracker->button_held_back;
    mtp_sort(out);
    return AI_OK;
}

static bool mtp_axes_valid(const struct ai_trackpad_axis_contract *axes)
{
    return axes && axes->valid && axes->x.valid && axes->y.valid &&
        axes->x.logical_min < axes->x.logical_max &&
        axes->y.logical_min < axes->y.logical_max &&
        axes->x.physical_min < axes->x.physical_max &&
        axes->y.physical_min < axes->y.physical_max;
}

static uint16_t mtp_normalize(int32_t value, int32_t minimum, int32_t maximum)
{
    long long clamped = value;
    unsigned long long delta;
    unsigned long long range;

    if (clamped < minimum)
        clamped = minimum;
    if (clamped > maximum)
        clamped = maximum;
    delta = (unsigned long long)(clamped - (long long)minimum);
    range = (unsigned long long)((long long)maximum - minimum);
    return (uint16_t)((delta * 4095ULL + range / 2ULL) / range);
}

enum ai_status ai_mtp_ptp_encode(const struct ai_trackpad_axis_contract *axes,
                                 const struct ai_mtp_out_frame *frame,
                                 uint16_t scan_time_100us,
                                 const struct ai_ptp_feature_state *features,
                                 uint8_t *report, size_t capacity, size_t *length)
{
    uint8_t index;
    uint8_t emitted = 0;

    if (!axes || !frame || !features || !report || !length)
        return AI_ERR_ARGUMENT;
    *length = 0;
    if (frame->count > AI_PTP_MAX_CONTACTS)
        return AI_ERR_LENGTH;
    if (!mtp_axes_valid(axes))
        return AI_ERR_PROTOCOL;
    if (features->input_mode != 3u || features->mode_change_pending ||
        (!features->surface_enabled && !features->button_enabled))
        return AI_OK;
    if (capacity < AI_PTP_INPUT_REPORT_SIZE)
        return AI_ERR_LENGTH;

    AI_MEMSET(report, AI_PTP_INPUT_REPORT_SIZE);
    report[0] = AI_PTP_REPORT_INPUT;
    if (features->surface_enabled) {
        for (index = 0; index < frame->count; ++index) {
            const struct ai_mtp_out_contact *source = &frame->contacts[index];
            uint8_t *destination = report + 1u + (size_t)emitted * 6u;
            uint16_t y;

            if (source->id >= AI_PTP_MAX_CONTACTS)
                return AI_ERR_PROTOCOL;
            y = mtp_normalize(source->y, axes->y.logical_min, axes->y.logical_max);
            /* bit 0 Confidence (usage 0x47), bit 1 Tip Switch (usage 0x42) */
            destination[0] = (uint8_t)((source->confident ? 1u : 0u) |
                                       (source->tip ? 2u : 0u));
            destination[1] = source->id;
            mtp_put_le16(destination + 2u, mtp_normalize(source->x, axes->x.logical_min,
                                                         axes->x.logical_max));
            /* MTP y grows upwards (Linux negates it), HID y downwards. */
            mtp_put_le16(destination + 4u, (uint16_t)(4095u - y));
            ++emitted;
        }
    }
    mtp_put_le16(report + 31u, scan_time_100us);
    report[33] = emitted;
    report[34] = features->button_enabled && frame->button ? 1u : 0u;
    *length = AI_PTP_INPUT_REPORT_SIZE;
    return AI_OK;
}

void ai_mtp_mouse_reset(struct ai_mtp_mouse_state *state)
{
    if (state)
        AI_MEMSET(state, sizeof(*state));
}

static int8_t mtp_clamp8(long long value)
{
    if (value > 127)
        return 127;
    if (value < -127)
        return -127;
    return (int8_t)value;
}

/* Logical units -> counts at AI_MTP_MOUSE_COUNTS_PER_INCH, keeping the remainder. */
static long long mtp_counts(const struct ai_trackpad_axis *axis, int32_t delta,
                            int32_t *residual)
{
    long long range = (long long)axis->logical_max - axis->logical_min;
    long long physical = (long long)axis->physical_max - axis->physical_min;
    long long divisor = range * 100;   /* physical is in 1/100 inch */
    long long scaled = (long long)delta * AI_MTP_MOUSE_COUNTS_PER_INCH * physical +
        *residual;
    long long counts = scaled / divisor;

    *residual = (int32_t)(scaled - counts * divisor);
    return counts;
}

/* Logical units for one wheel detent on this axis. */
static int32_t mtp_detent(const struct ai_trackpad_axis *axis)
{
    long long range = (long long)axis->logical_max - axis->logical_min;
    long long physical = (long long)axis->physical_max - axis->physical_min;
    long long units = range * AI_MTP_SCROLL_HUNDREDTHS_INCH / physical;

    return units > 0 ? (int32_t)units : 1;
}

enum ai_status ai_mtp_mouse_encode(struct ai_mtp_mouse_state *state,
                                   const struct ai_trackpad_axis_contract *axes,
                                   const struct ai_mtp_out_frame *frame,
                                   const struct ai_ptp_feature_state *features,
                                   uint8_t *report, size_t capacity, size_t *length)
{
    const struct ai_mtp_out_contact *fingers[2] = {NULL, NULL};
    uint8_t confident = 0;
    uint8_t buttons = 0;
    long long dx = 0;
    long long dy = 0;
    long long wheel = 0;
    long long pan = 0;
    uint8_t index;

    if (!state || !axes || !frame || !features || !report || !length)
        return AI_ERR_ARGUMENT;
    *length = 0;
    if (!mtp_axes_valid(axes))
        return AI_ERR_PROTOCOL;
    if (features->input_mode != 0u || features->mode_change_pending)
        return AI_OK;
    if (capacity < AI_MTP_MOUSE_REPORT_SIZE)
        return AI_ERR_LENGTH;

    for (index = 0; index < frame->count; ++index) {
        const struct ai_mtp_out_contact *contact = &frame->contacts[index];

        if (!contact->tip || !contact->confident)
            continue;
        if (confident < 2u)
            fingers[confident] = contact;
        ++confident;
    }

    if (features->button_enabled && frame->button) {
        /* the button chosen at the press holds until release */
        buttons = state->buttons ? state->buttons : (confident >= 2u ? 2u : 1u);
    }

    if (!features->surface_enabled || confident == 0u || confident > 2u) {
        state->tracking = false;
    } else {
        int32_t x = confident == 1u ? fingers[0]->x :
            (int32_t)(((long long)fingers[0]->x + fingers[1]->x) / 2);
        int32_t y = confident == 1u ? fingers[0]->y :
            (int32_t)(((long long)fingers[0]->y + fingers[1]->y) / 2);

        if (state->tracking && state->tracked_count == confident &&
            state->tracked_id == fingers[0]->id) {
            int32_t delta_x = x - state->last_x;
            int32_t delta_y = y - state->last_y;

            if (confident == 1u) {
                dx = mtp_counts(&axes->x, delta_x, &state->residual_x);
                /* MTP y grows upwards, mouse y downwards */
                dy = mtp_counts(&axes->y, -delta_y, &state->residual_y);
            } else {
                int32_t detent_x = mtp_detent(&axes->x);
                int32_t detent_y = mtp_detent(&axes->y);

                long long steps_y;
                long long steps_x;

                /*
                 * Content follows the fingers, the Windows Precision
                 * Touchpad default ("down motion scrolls up"): fingers up
                 * (MTP y grows upwards) = wheel back, fingers right = pan left.
                 */
                state->scroll_y += delta_y;
                state->scroll_x += delta_x;
                steps_y = state->scroll_y / detent_y;
                steps_x = state->scroll_x / detent_x;
                state->scroll_y -= (int32_t)(steps_y * detent_y);
                state->scroll_x -= (int32_t)(steps_x * detent_x);
                wheel = -steps_y;
                pan = -steps_x;
            }
        } else {
            state->tracking = true;
            state->tracked_count = confident;
            state->tracked_id = fingers[0]->id;
            state->residual_x = 0;
            state->residual_y = 0;
            state->scroll_x = 0;
            state->scroll_y = 0;
        }
        state->last_x = x;
        state->last_y = y;
    }

    if (buttons == state->buttons && dx == 0 && dy == 0 && wheel == 0 && pan == 0)
        return AI_OK;
    state->buttons = buttons;
    AI_MEMSET(report, AI_MTP_MOUSE_REPORT_SIZE);
    report[0] = AI_MTP_MOUSE_REPORT_ID;
    report[1] = buttons;
    report[2] = (uint8_t)mtp_clamp8(dx);
    report[3] = (uint8_t)mtp_clamp8(dy);
    report[4] = (uint8_t)mtp_clamp8(wheel);
    report[5] = (uint8_t)mtp_clamp8(pan);
    *length = AI_MTP_MOUSE_REPORT_SIZE;
    return AI_OK;
}

enum ai_status ai_mtp_mouse_encode_release(struct ai_mtp_mouse_state *state,
                                           uint8_t *report, size_t capacity,
                                           size_t *length)
{
    if (!state || !report || !length)
        return AI_ERR_ARGUMENT;
    *length = 0;
    if (capacity < AI_MTP_MOUSE_REPORT_SIZE)
        return AI_ERR_LENGTH;
    ai_mtp_mouse_reset(state);
    AI_MEMSET(report, AI_MTP_MOUSE_REPORT_SIZE);
    report[0] = AI_MTP_MOUSE_REPORT_ID;
    *length = AI_MTP_MOUSE_REPORT_SIZE;
    return AI_OK;
}
