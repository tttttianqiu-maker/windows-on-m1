/*
 * J613 native touch path (apple_mtp_touch.c): MTP 0x75 decode, contact
 * tracking (ids, palms, suppression), Precision Touchpad and mouse encoding.
 */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "apple_mtp.h"

struct finger {
    uint8_t id, hover, type;
    int16_t x, y;
    uint16_t major, minor;
    int16_t tool;           /* tool_major (0: 600, a fingertip) */
};

static void put16(uint8_t *p, int v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)((unsigned)v >> 8);
}

static size_t build(uint8_t *r, const struct finger *f, uint8_t n, uint8_t buttons)
{
    size_t len = AI_MTP_HEADER_SIZE + (size_t)n * AI_MTP_FINGER_SIZE;

    memset(r, 0, len);
    r[0] = AI_MTP_TRACKPAD_REPORT_ID;
    r[AI_MTP_NFINGERS_OFFSET] = n;
    r[AI_MTP_BUTTON_OFFSET] = buttons;
    for (uint8_t i = 0; i < n; i++) {
        uint8_t *b = r + AI_MTP_HEADER_SIZE + (size_t)i * AI_MTP_FINGER_SIZE;
        b[AI_MTP_FINGER_ID] = f[i].id;
        b[AI_MTP_FINGER_HOVER] = f[i].hover ? f[i].hover : 4;
        b[AI_MTP_FINGER_TYPE] = f[i].type ? f[i].type : 2;
        put16(b + AI_MTP_FINGER_X, f[i].x);
        put16(b + AI_MTP_FINGER_Y, f[i].y);
        put16(b + AI_MTP_FINGER_TOUCH_MAJOR, f[i].major ? f[i].major : 300);
        put16(b + AI_MTP_FINGER_TOUCH_MINOR, f[i].minor ? f[i].minor : 250);
        put16(b + AI_MTP_FINGER_TOOL_MAJOR, f[i].tool ? f[i].tool : 600);
    }
    return len;
}

static struct ai_mtp_tracker tracker;

static void step(const struct finger *f, uint8_t n, uint8_t buttons,
                 struct ai_mtp_out_frame *out)
{
    uint8_t r[AI_MTP_HEADER_SIZE + AI_MTP_MAX_FINGERS * AI_MTP_FINGER_SIZE];
    struct ai_mtp_frame frame;
    size_t len = build(r, f, n, buttons);

    assert(ai_mtp_touch_decode(r, len, &frame) == AI_OK);
    assert(ai_mtp_tracker_update(&tracker, &frame, out) == AI_OK);
}

static const struct ai_mtp_out_contact *by_id(const struct ai_mtp_out_frame *o, uint8_t id)
{
    for (uint8_t i = 0; i < o->count; i++)
        if (o->contacts[i].id == id)
            return &o->contacts[i];
    return NULL;
}

/* 128.40 mm x 80.00 mm, x -3000..3200, y -1992..2100 (J313 0xd9 fixture) */
static struct ai_trackpad_axis_contract axes(void)
{
    struct ai_trackpad_dimensions d = {12840, 8000, -3000, -1992, 3200, 2100, true};
    struct ai_trackpad_axis_contract a;

    assert(ai_trackpad_axis_contract_from_dimensions(&d, &a) == AI_OK);
    return a;
}

static void test_decode(void)
{
    uint8_t r[512];
    struct ai_mtp_frame frame;
    struct finger f[4] = {
        {1, 4, 2, 100, 200, 300, 250, 0},
        {2, 1, 2, 0, 0, 300, 250, 0},          /* hovering: skipped */
        {3, 6, 2, 0, 0, 300, 250, 0},          /* beyond LIFTING: skipped */
        {4, 3, 7, -5, -6, 300, 250, 0},     /* palm type, fingertip-sized */
    };
    size_t len = build(r, f, 4, 0x81);

    assert(ai_mtp_touch_decode(r, len, &frame) == AI_OK);
    assert(frame.button && frame.count == 2 && frame.ignored == 2);
    assert(frame.contacts[0].x == 100 && frame.contacts[0].y == 200 && !frame.contacts[0].palm);
    /* type 7 alone is no palm any more: a hand class needs a tool area past 1200 */
    assert(frame.contacts[1].x == -5 && frame.contacts[1].y == -6 && !frame.contacts[1].palm);
    assert(frame.contacts[1].type == 7 && !frame.contacts[1].hand_class &&
           frame.contacts[1].tool_major == 600);
    /* zero touch size is not a touch */
    put16(r + AI_MTP_HEADER_SIZE + AI_MTP_FINGER_TOUCH_MAJOR, 0);
    assert(ai_mtp_touch_decode(r, len, &frame) == AI_OK && frame.count == 1);
    /* size-based palm: major or minor above 800 (libinput MTP quirk 1600 / 2) */
    f[0].major = 801;
    build(r, f, 1, 0);
    assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE + AI_MTP_FINGER_SIZE, &frame) == AI_OK);
    assert(frame.contacts[0].palm);
    f[0].major = 800;
    f[0].minor = 801;
    build(r, f, 1, 0);
    assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE + AI_MTP_FINGER_SIZE, &frame) == AI_OK);
    assert(frame.contacts[0].palm);
    f[0].minor = 800;
    build(r, f, 1, 0);
    assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE + AI_MTP_FINGER_SIZE, &frame) == AI_OK);
    assert(!frame.contacts[0].palm);
    /* hand classes 6..8 and 12 past tool area 1200; 10 (corner finger) is none */
    {
        static const struct { uint8_t type; int16_t tool; bool hand; } cases[] = {
            {6, 1201, true}, {7, 1201, true}, {8, 1201, true}, {12, 1201, true},
            {7, 1200, false}, {5, 1500, false}, {9, 1500, false}, {10, 1500, false},
            {11, 1500, false}, {13, 1500, false}, {7, -1500, false},
        };
        for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
            struct finger g = {1, 4, cases[i].type, 0, 0, 300, 250, cases[i].tool};
            build(r, &g, 1, 0);
            assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE + AI_MTP_FINGER_SIZE, &frame) == AI_OK);
            assert(frame.contacts[0].hand_class == cases[i].hand && !frame.contacts[0].palm);
            assert(frame.contacts[0].tool_major == cases[i].tool);
        }
    }
    /* any contact past tool area 2200 is a palm on its own, whatever its class */
    {
        struct finger g = {1, 4, 2, 0, 0, 300, 250, 2201};
        build(r, &g, 1, 0);
        assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE + AI_MTP_FINGER_SIZE, &frame) == AI_OK);
        assert(frame.contacts[0].palm && !frame.contacts[0].hand_class);
        g.tool = 2200;
        build(r, &g, 1, 0);
        assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE + AI_MTP_FINGER_SIZE, &frame) == AI_OK);
        assert(!frame.contacts[0].palm);
    }
    f[0].major = 300;
    f[0].minor = 250;
    build(r, f, 1, 0);
    /* exact length, id, finger limit */
    assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE + AI_MTP_FINGER_SIZE + 1, &frame) == AI_ERR_LENGTH);
    assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE - 1, &frame) == AI_ERR_LENGTH);
    r[AI_MTP_NFINGERS_OFFSET] = 12;
    assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE + 12 * AI_MTP_FINGER_SIZE, &frame) == AI_ERR_LENGTH);
    r[0] = 0x74;
    assert(ai_mtp_touch_decode(r, AI_MTP_HEADER_SIZE, &frame) == AI_ERR_PROTOCOL);
}

static void test_tracker(void)
{
    struct ai_mtp_out_frame o;
    struct finger f[7];

    memset(f, 0, sizeof(f));
    ai_mtp_tracker_reset(&tracker);

    /* a finger that grows into a palm loses Confidence and never gets it back */
    f[0] = (struct finger){1, 4, 2, 0, 0, 300, 250, 0};
    step(f, 1, 0, &o);
    assert(o.count == 1 && o.contacts[0].tip && o.contacts[0].confident);
    f[0].major = 1000;
    step(f, 1, 0, &o);
    assert(o.contacts[0].tip && !o.contacts[0].confident && o.confident_count == 0);
    f[0].major = 300;
    step(f, 1, 0, &o);
    assert(!o.contacts[0].confident);
    step(f, 0, 0, &o);
    assert(o.count == 1 && !o.contacts[0].tip && !o.contacts[0].confident);
    step(f, 0, 0, &o);
    assert(o.count == 0);

    /*
     * Hand-class palm rule: a class that flickers onto a finger for one report
     * leaves it confident; two consecutive reports make it a palm for life.
     */
    f[0] = (struct finger){2, 4, 2, 0, 0, 300, 250, 900};
    step(f, 1, 0, &o);
    assert(o.contacts[0].confident);
    f[0].type = 12;
    f[0].tool = 1300;
    step(f, 1, 0, &o);                     /* one report in a hand class */
    assert(o.contacts[0].tip && o.contacts[0].confident);
    f[0].type = 2;
    step(f, 1, 0, &o);
    assert(o.contacts[0].confident);
    f[0].type = 7;
    step(f, 1, 0, &o);
    assert(o.contacts[0].confident);       /* not two in a row yet */
    f[0].type = 2;
    step(f, 1, 0, &o);
    f[0].type = 7;
    step(f, 1, 0, &o);
    assert(o.contacts[0].confident);
    step(f, 1, 0, &o);                     /* second consecutive report */
    assert(o.contacts[0].tip && !o.contacts[0].confident && o.confident_count == 0);
    f[0].type = 2;
    f[0].tool = 900;
    step(f, 1, 0, &o);
    assert(!o.contacts[0].confident);      /* sticky until it lifts */
    step(f, 0, 0, &o);
    assert(o.count == 1 && !o.contacts[0].tip);
    step(f, 0, 0, &o);

    /* a hand class past the class threshold only counts with a large tool area */
    f[0] = (struct finger){3, 4, 7, 0, 0, 300, 250, 1100};
    step(f, 1, 0, &o);
    step(f, 1, 0, &o);
    step(f, 1, 0, &o);
    assert(o.contacts[0].confident);
    /* a new contact in a hand class: confident in its first report, palm in its second */
    step(f, 0, 0, &o);
    step(f, 0, 0, &o);
    f[0].tool = 1500;
    step(f, 1, 0, &o);
    assert(o.count == 1 && o.contacts[0].confident);
    step(f, 1, 0, &o);
    assert(!o.contacts[0].confident);
    step(f, 0, 0, &o);
    step(f, 0, 0, &o);
    /* past 2200 a new contact is a palm in its very first report */
    f[0] = (struct finger){4, 4, 2, 0, 0, 300, 250, 2500};
    step(f, 1, 0, &o);
    assert(o.count == 1 && o.contacts[0].tip && !o.contacts[0].confident);
    step(f, 0, 0, &o);
    step(f, 0, 0, &o);
    assert(o.count == 0);

    /* crossing fingers keep their ids (position and firmware id matching) */
    f[0] = (struct finger){5, 4, 2, -200, 0, 300, 250, 0};
    f[1] = (struct finger){6, 4, 2, 200, 0, 300, 250, 0};
    step(f, 2, 0, &o);
    assert(by_id(&o, 0)->x == -200 && by_id(&o, 1)->x == 200);
    for (int s = 0; s < 4; s++) {
        f[0].x = (int16_t)(f[0].x + 100);
        f[1].x = (int16_t)(f[1].x - 100);
        /* firmware reports them in the other order */
        struct finger swapped[2] = {f[1], f[0]};
        step(swapped, 2, 0, &o);
    }
    assert(by_id(&o, 0)->x == 200 && by_id(&o, 1)->x == -200);

    /* a far jump under another firmware id is a lift plus a new touch, and the
       lifted id is not reused in the same frame */
    f[1] = (struct finger){9, 4, 2, -2900, 1900, 300, 250, 0};
    step(f, 2, 0, &o);
    assert(o.count == 3 && !by_id(&o, 1)->tip && by_id(&o, 2)->tip && by_id(&o, 2)->x == -2900);
    /* the same far jump with the same firmware id is the same contact */
    f[1].y = -1900;             /* 38 mm in one frame */
    step(f, 2, 0, &o);
    assert(o.count == 2 && by_id(&o, 2)->tip && by_id(&o, 2)->y == -1900);
    step(f, 0, 0, &o);
    ai_mtp_tracker_reset(&tracker);

    /* six contacts: the sixth is suppressed for its lifetime */
    for (int i = 0; i < 6; i++)
        f[i] = (struct finger){(uint8_t)(20 + i), 4, 2, (int16_t)(-2500 + 1000 * i), 0, 300, 250, 0};
    step(f, 6, 0, &o);
    assert(o.count == 5 && o.active_count == 5 && o.suppressed_count == 1);
    for (uint8_t i = 0; i < 5; i++)
        assert(o.contacts[i].id == i);
    step(f + 1, 5, 0, &o);                 /* id 0 lifts */
    assert(o.count == 5 && !by_id(&o, 0)->tip && o.suppressed_count == 1);
    step(f + 1, 5, 0, &o);
    assert(o.count == 4 && o.suppressed_count == 1 && !by_id(&o, 0));
    /* a new touch takes the free id 0, the suppressed one stays out */
    f[6] = (struct finger){40, 4, 2, 0, -1500, 300, 250, 0};
    step(f + 1, 6, 0, &o);
    assert(o.count == 5 && by_id(&o, 0)->tip && by_id(&o, 0)->y == -1500);

    /* release for a mode switch / Dx, then those contacts stay suppressed */
    ai_mtp_tracker_release(&tracker, &o);
    assert(o.count == 5 && o.active_count == 0);
    for (uint8_t i = 0; i < 5; i++)
        assert(!o.contacts[i].tip && o.contacts[i].id == i);
    ai_mtp_tracker_suppress(&tracker);
    step(f + 1, 6, 1, &o);
    assert(o.count == 0 && o.button && o.suppressed_count == 6);
    step(f, 0, 0, &o);
    step(f, 1, 0, &o);
    assert(o.count == 1 && o.contacts[0].id == 0 && o.contacts[0].tip);
}

static void test_ptp_encode(void)
{
    struct ai_trackpad_axis_contract a = axes();
    struct ai_ptp_feature_state features;
    struct ai_mtp_out_frame o;
    uint8_t r[AI_PTP_INPUT_REPORT_SIZE];
    size_t len;

    memset(&o, 0, sizeof(o));
    o.count = 2;
    o.button = true;
    o.contacts[0] = (struct ai_mtp_out_contact){true, true, 0, -3000, 2100};
    o.contacts[1] = (struct ai_mtp_out_contact){true, false, 1, 3200, -1992};
    ai_ptp_feature_init(&features);

    /* mouse mode (default): nothing on report 1 */
    assert(ai_mtp_ptp_encode(&a, &o, 7, &features, r, sizeof(r), &len) == AI_OK && len == 0);
    features.input_mode = 3;
    assert(ai_mtp_ptp_encode(&a, &o, 0x1234, &features, r, sizeof(r), &len) == AI_OK);
    assert(len == AI_PTP_INPUT_REPORT_SIZE && r[0] == AI_PTP_REPORT_INPUT);
    assert(r[1] == 3 && r[2] == 0 && (r[3] | r[4] << 8) == 0 && (r[5] | r[6] << 8) == 0);
    assert(r[7] == 2 && r[8] == 1 && (r[9] | r[10] << 8) == 4095 && (r[11] | r[12] << 8) == 4095);
    assert((r[31] | r[32] << 8) == 0x1234 && r[33] == 2 && r[34] == 1);
    /* selective reporting */
    features.surface_enabled = false;
    assert(ai_mtp_ptp_encode(&a, &o, 0, &features, r, sizeof(r), &len) == AI_OK);
    assert(len && r[33] == 0 && r[34] == 1);
    features.surface_enabled = true;
    features.button_enabled = false;
    assert(ai_mtp_ptp_encode(&a, &o, 0, &features, r, sizeof(r), &len) == AI_OK);
    assert(len && r[33] == 2 && r[34] == 0);
    features.surface_enabled = false;
    assert(ai_mtp_ptp_encode(&a, &o, 0, &features, r, sizeof(r), &len) == AI_OK && len == 0);
    /* a pending mode change reports nothing */
    ai_ptp_feature_init(&features);
    features.input_mode = 3;
    features.mode_change_pending = true;
    assert(ai_mtp_ptp_encode(&a, &o, 0, &features, r, sizeof(r), &len) == AI_OK && len == 0);
    features.mode_change_pending = false;
    assert(ai_mtp_ptp_encode(&a, &o, 0, &features, r, 34, &len) == AI_ERR_LENGTH);
    o.contacts[1].id = 5;
    assert(ai_mtp_ptp_encode(&a, &o, 0, &features, r, sizeof(r), &len) == AI_ERR_PROTOCOL);
}

static void test_mouse(void)
{
    struct ai_trackpad_axis_contract a = axes();
    struct ai_ptp_feature_state features;
    struct ai_mtp_mouse_state mouse;
    struct ai_mtp_out_frame o;
    uint8_t r[AI_MTP_MOUSE_REPORT_SIZE];
    size_t len;
    int total = 0;

    ai_ptp_feature_init(&features);
    ai_mtp_mouse_reset(&mouse);
    memset(&o, 0, sizeof(o));
    o.count = 1;
    o.contacts[0] = (struct ai_mtp_out_contact){true, true, 0, 0, 0};
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && len == 0);
    /* 1 logical unit steps add up: 620 units = 1/10 of 128.40 mm = 0.505 in ~ 202 counts */
    for (int i = 0; i < 620; i++) {
        o.contacts[0].x++;
        assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK);
        if (len) {
            assert(r[0] == AI_MTP_MOUSE_REPORT_ID && r[1] == 0 && r[3] == 0);
            total += (int8_t)r[2];
        }
    }
    assert(total >= 200 && total <= 204);
    /* a palm does not move the pointer */
    o.contacts[0].confident = false;
    o.contacts[0].x += 500;
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && len == 0);
    /* three fingers neither move nor scroll */
    o.count = 3;
    for (int i = 0; i < 3; i++)
        o.contacts[i] = (struct ai_mtp_out_contact){true, true, (uint8_t)i, i * 100, 0};
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && len == 0);
    for (int i = 0; i < 3; i++)
        o.contacts[i].y += 500;
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && len == 0);
    /* two fingers right: pan left (content follows the fingers) */
    o.count = 2;
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && len == 0);
    o.contacts[0].x += 400;
    o.contacts[1].x += 400;
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && len);
    assert((int8_t)r[5] < 0 && r[4] == 0 && r[2] == 0 && r[3] == 0);
    /* button held, then everything released */
    o.button = true;
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && r[1] == 2);
    features.button_enabled = false;
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && len && r[1] == 0);
    features.button_enabled = true;
    assert(ai_mtp_mouse_encode_release(&mouse, r, sizeof(r), &len) == AI_OK);
    assert(len == AI_MTP_MOUSE_REPORT_SIZE && r[0] == AI_MTP_MOUSE_REPORT_ID && !r[1] && !r[2]);
    /* only in input mode 0 */
    features.input_mode = 3;
    o.contacts[0].x += 400;
    assert(ai_mtp_mouse_encode(&mouse, &a, &o, &features, r, sizeof(r), &len) == AI_OK && len == 0);
}

static void step_at(const struct finger *f, uint8_t n, uint8_t buttons, uint64_t now,
                    struct ai_mtp_out_frame *out)
{
    uint8_t r[AI_MTP_HEADER_SIZE + AI_MTP_MAX_FINGERS * AI_MTP_FINGER_SIZE];
    struct ai_mtp_frame frame;
    size_t len = build(r, f, n, buttons);

    assert(ai_mtp_touch_decode(r, len, &frame) == AI_OK);
    assert(ai_mtp_tracker_update_at(&tracker, &frame, now, out) == AI_OK);
}

/* Optional palm rules (Glass): typing window, edge strips, palm-only click. */
static void test_palm_options(void)
{
    struct ai_trackpad_axis_contract a = axes();
    struct ai_mtp_palm_options o;
    struct ai_mtp_out_frame out;
    struct finger mid = {1, 4, 2, 100, 0, 300, 250, 0};
    struct finger left = {2, 4, 2, -2900, 0, 300, 250, 0};   /* x -3000..3200: left 10% */
    struct finger palm = {3, 4, 2, 1000, -1500, 900, 900, 0}; /* size palm */
    uint8_t last[6] = {0};
    uint8_t kbd[10] = {1, 0, 0, 0, 0, 0, 0, 0, 0, 0};

    /* default: everything off, a key press changes nothing */
    memset(&tracker, 0, sizeof(tracker));
    ai_mtp_tracker_note_key(&tracker, 1000);
    step_at(&mid, 1, 0, 1010, &out);
    assert(out.count == 1 && out.contacts[0].confident);
    step_at(&mid, 0, 0, 1020, &out);
    /* a click with only a palm down is reported unless asked otherwise */
    step_at(&palm, 1, 1, 1030, &out);
    assert(out.button && out.confident_count == 0 && out.active_count == 1);
    step_at(&palm, 0, 0, 1040, &out);
    assert(tracker.counters.typing == 0 && tracker.counters.clicks == 0);

    /* configure: clamped, edge strips from the x range (6200 wide, 10% = 620) */
    o.typing_delay_ms = 60000;
    o.edge_zone_percent = 90;
    o.suppress_palm_click = true;
    ai_mtp_tracker_configure(&tracker, &o, &a);
    assert(tracker.options.typing_delay_ms == AI_MTP_TYPING_DELAY_MAX_MS);
    assert(tracker.options.edge_zone_percent == AI_MTP_EDGE_ZONE_MAX_PERCENT);
    o.typing_delay_ms = 300;
    o.edge_zone_percent = 10;
    ai_mtp_tracker_configure(&tracker, &o, &a);
    assert(tracker.edge_valid && tracker.edge_left == -2380 && tracker.edge_right == 2580);
    /* reset keeps the configuration, drops the typing window */
    ai_mtp_tracker_note_key(&tracker, 5000);
    ai_mtp_tracker_reset(&tracker);
    assert(tracker.options.typing_delay_ms == 300 && tracker.edge_valid && !tracker.key_seen);
    /* no axes: no edge strips */
    ai_mtp_tracker_configure(&tracker, &o, NULL);
    assert(!tracker.edge_valid && tracker.options.typing_delay_ms == 300);
    ai_mtp_tracker_configure(&tracker, &o, &a);

    /* typing window: a touch that starts 299 ms after a key is a palm for life */
    ai_mtp_tracker_note_key(&tracker, 10000);
    step_at(&mid, 1, 0, 10299, &out);
    assert(out.count == 1 && out.contacts[0].tip && !out.contacts[0].confident);
    assert(tracker.counters.typing == 1);
    step_at(&mid, 1, 0, 11000, &out);       /* window over: stays a palm */
    assert(!out.contacts[0].confident);
    step_at(&mid, 0, 0, 11010, &out);
    /* a touch at 300 ms is outside the window */
    ai_mtp_tracker_note_key(&tracker, 20000);
    step_at(&mid, 1, 0, 20300, &out);
    assert(out.contacts[0].confident && tracker.counters.typing == 1);
    /* a pointing finger keeps pointing while typing, unless it is in an edge strip */
    ai_mtp_tracker_note_key(&tracker, 20400);
    step_at(&mid, 1, 0, 20410, &out);
    assert(out.contacts[0].confident && tracker.counters.edge == 0);
    {
        struct finger moved = mid;

        moved.x = 3000;                     /* right strip (> 2580) */
        step_at(&moved, 1, 0, 20420, &out);
        assert(!out.contacts[0].confident && tracker.counters.edge == 1);
        step_at(&moved, 0, 0, 20430, &out);
    }
    /* outside the typing window an edge touch is a normal finger */
    step_at(&left, 1, 0, 30000, &out);
    assert(out.contacts[0].confident);
    step_at(&left, 0, 0, 30010, &out);
    /* a clock that went backwards is no typing window */
    ai_mtp_tracker_note_key(&tracker, 40000);
    step_at(&mid, 1, 0, 39990, &out);
    assert(out.contacts[0].confident);
    step_at(&mid, 0, 0, 39995, &out);
    /* ai_mtp_tracker_update (no clock) never sees the window */
    ai_mtp_tracker_note_key(&tracker, 0);
    step(&mid, 1, 0, &out);
    assert(out.contacts[0].confident);
    step(&mid, 0, 0, &out);

    /* palm-only click: held back for the whole press, counted once */
    step_at(&palm, 1, 0, 50000, &out);
    step_at(&palm, 1, 1, 50010, &out);
    assert(!out.button && tracker.counters.clicks == 1);
    {
        struct finger both[2] = {palm, mid};

        both[1].x = 0;                      /* a finger joins: the press stays held back */
        step_at(both, 2, 1, 50020, &out);
        assert(!out.button && out.confident_count == 1);
        step_at(both, 2, 0, 50030, &out);   /* released */
        assert(!out.button);
        step_at(both, 2, 1, 50040, &out);   /* a new press with a finger down counts */
        assert(out.button && tracker.counters.clicks == 1);
        step_at(both, 0, 0, 50050, &out);
    }
    /* a click with nothing touching is not a palm click */
    step_at(&mid, 0, 1, 50060, &out);
    assert(out.button);
    step_at(&mid, 0, 0, 50070, &out);
    /* the button state goes with ai_mtp_tracker_reset */
    step_at(&palm, 1, 1, 50080, &out);
    assert(!out.button && tracker.counters.clicks == 2);
    ai_mtp_tracker_reset(&tracker);
    step_at(&mid, 1, 1, 50090, &out);
    assert(out.button);
    step_at(&mid, 0, 0, 50100, &out);

    /* new key press detection (Glass rule) */
    assert(!ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)));
    kbd[1] = 0x02;                          /* Shift alone */
    assert(!ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)));
    kbd[3] = 0x04;                          /* + A */
    assert(ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)));
    assert(!ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)));   /* still held */
    kbd[4] = 0x05;                          /* + B in the next slot */
    assert(ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)));
    kbd[3] = 0x05;                          /* A up, B moves to slot 0 */
    kbd[4] = 0;
    assert(!ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)));
    memset(kbd + 3, 1, 6);                  /* rollover error: state kept */
    assert(!ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)) && last[0] == 0x05);
    memset(kbd + 3, 0, 6);
    kbd[3] = 0x05;
    assert(!ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)));
    kbd[0] = 2;                             /* consumer report: not a key press */
    kbd[3] = 0x06;
    assert(!ai_mtp_keyboard_new_key(last, kbd, sizeof(kbd)));
    kbd[0] = 1;
    assert(!ai_mtp_keyboard_new_key(last, kbd, 8));
    assert(!ai_mtp_keyboard_new_key(NULL, kbd, sizeof(kbd)));
    ai_mtp_tracker_configure(NULL, &o, &a);
    ai_mtp_tracker_note_key(NULL, 1);
    memset(&tracker, 0, sizeof(tracker));
}

int main(void)
{
    test_decode();
    test_tracker();
    test_ptp_encode();
    test_mouse();
    test_palm_options();
    printf("apple_mtp_touch: all tests passed\n");
    return 0;
}
