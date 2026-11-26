// Плагин ETS2 для автопилота.
//  * Телеметрия: пишет положение, скорость, ограничения и настройку тягача в общую память.
//  * Управление: semantical-устройство «ets2ap» — руль, газ, тормоз и поворотники.
//    Игра прибавляет их к управлению водителя, привязывать ничего не нужно.
//  Если программа автопилота перестала отвечать дольше 300 мс, плагин сам отдаёт нули.

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <string.h>
#include <stdio.h>
#include <stdarg.h>
#include <math.h>

#include "scssdk_telemetry.h"
#include "scssdk_input.h"
#include "eurotrucks2/scssdk_eut2.h"
#include "eurotrucks2/scssdk_telemetry_eut2.h"
#include "common/scssdk_telemetry_common_channels.h"
#include "common/scssdk_telemetry_common_configs.h"
#include "common/scssdk_telemetry_truck_common_channels.h"
#include "common/scssdk_telemetry_trailer_common_channels.h"

#include "shared.h"

static HANDLE g_tel_map = nullptr, g_ctl_map = nullptr;
static ApTelemetry *g_tel = nullptr;
static ApControl *g_ctl = nullptr;
static scs_log_t g_log = nullptr;

static void log_msg(scs_log_type_t type, const char *fmt, ...)
{
    if (!g_log) return;
    char buf[512] = "[ets2ap] ";
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf + 9, sizeof(buf) - 9, fmt, ap);
    va_end(ap);
    g_log(type, buf);
}

// свет тягача (каналы telemetry) — плагин пишет их в ApControl.light_state
static uint32_t g_l_park, g_l_low, g_l_high, g_l_beacon, g_wipers;

static bool open_shared()
{
    if (g_tel && g_ctl) return true;
    g_tel_map = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0,
                                   sizeof(ApTelemetry), AP_TELEMETRY_NAME);
    g_ctl_map = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0,
                                   sizeof(ApControl), AP_CONTROL_NAME);
    if (!g_tel_map || !g_ctl_map) return false;
    g_tel = (ApTelemetry *)MapViewOfFile(g_tel_map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(ApTelemetry));
    g_ctl = (ApControl *)MapViewOfFile(g_ctl_map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(ApControl));
    if (!g_tel || !g_ctl) return false;
    memset(g_tel, 0, sizeof(ApTelemetry));
    g_tel->magic = AP_MAGIC;
    g_tel->version = AP_VERSION;
    // управление не обнуляем: программа могла открыть его раньше игры
    return true;
}

static void close_shared()
{
    if (g_tel) { UnmapViewOfFile(g_tel); g_tel = nullptr; }
    if (g_ctl) { UnmapViewOfFile(g_ctl); g_ctl = nullptr; }
    if (g_tel_map) { CloseHandle(g_tel_map); g_tel_map = nullptr; }
    if (g_ctl_map) { CloseHandle(g_ctl_map); g_ctl_map = nullptr; }
}

static inline void write_begin() { if (g_tel) { g_tel->seq++; MemoryBarrier(); } }
static inline void write_end()   { if (g_tel) { MemoryBarrier(); g_tel->seq++; } }

// ---------------------------------------------------------------- телеметрия

#define UNUSED(x)

SCSAPI_VOID on_frame_start(const scs_event_t UNUSED(e), const void *const info, const scs_context_t UNUSED(c))
{
    if (!g_tel) return;
    write_begin();
    const scs_telemetry_frame_start_t *fs = static_cast<const scs_telemetry_frame_start_t *>(info);
    g_tel->sim_time_us = fs->paused_simulation_time;
}

SCSAPI_VOID on_frame_end(const scs_event_t UNUSED(e), const void *const UNUSED(info), const scs_context_t UNUSED(c))
{
    if (!g_tel) return;
    g_tel->frame++;
    write_end();
}

SCSAPI_VOID on_pause(const scs_event_t e, const void *const UNUSED(info), const scs_context_t UNUSED(c))
{
    if (!g_tel) return;
    g_tel->paused = (e == SCS_TELEMETRY_EVENT_paused) ? 1u : 0u;
}

static void copy_fvector(float *dst, const scs_value_t &v)
{
    dst[0] = v.value_fvector.x; dst[1] = v.value_fvector.y; dst[2] = v.value_fvector.z;
}

SCSAPI_VOID on_config(const scs_event_t UNUSED(e), const void *const info, const scs_context_t UNUSED(c))
{
    if (!g_tel) return;
    const scs_telemetry_configuration_t *cfg = static_cast<const scs_telemetry_configuration_t *>(info);
    const bool truck = strcmp(cfg->id, SCS_TELEMETRY_CONFIG_truck) == 0;
    const bool trailer = strcmp(cfg->id, "trailer.0") == 0;
    const bool job = strcmp(cfg->id, SCS_TELEMETRY_CONFIG_job) == 0;
    if (job) {
        write_begin();
        g_tel->dest_city[0] = g_tel->dest_company[0] = 0;
        g_tel->job_active = 0;
        for (const scs_named_value_t *a = cfg->attributes; a && a->name; ++a) {
            if (a->value.type != SCS_VALUE_TYPE_string || !a->value.value_string.value) continue;
            if (!strcmp(a->name, SCS_TELEMETRY_CONFIG_ATTRIBUTE_destination_city_id)) {
                strncpy_s(g_tel->dest_city, a->value.value_string.value, _TRUNCATE);
                g_tel->job_active = 1;
            } else if (!strcmp(a->name, SCS_TELEMETRY_CONFIG_ATTRIBUTE_destination_company_id)) {
                strncpy_s(g_tel->dest_company, a->value.value_string.value, _TRUNCATE);
            }
        }
        g_tel->job_seq++;
        write_end();
        return;
    }
    if (!truck && !trailer) return;

    write_begin();
    if (truck) {
        g_tel->wheel_count = 0;
        g_tel->wheel_steerable_mask = 0;
    } else {
        g_tel->trailer_wheel_count = 0;
    }
    for (const scs_named_value_t *a = cfg->attributes; a && a->name; ++a) {
        const char *n = a->name;
        const scs_u32_t i = a->index;
        if (truck) {
            if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_cabin_position)) copy_fvector(g_tel->cabin_pos, a->value);
            else if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_head_position)) copy_fvector(g_tel->head_pos, a->value);
            else if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_hook_position)) copy_fvector(g_tel->hook_pos, a->value);
            else if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_wheel_count)) g_tel->wheel_count = min(a->value.value_u32.value, (scs_u32_t)AP_MAX_WHEELS);
            else if (i < AP_MAX_WHEELS) {
                if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_wheel_position)) copy_fvector(g_tel->wheel_pos[i], a->value);
                else if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_wheel_radius)) g_tel->wheel_radius[i] = a->value.value_float.value;
                else if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_wheel_steerable) && a->value.value_bool.value)
                    g_tel->wheel_steerable_mask |= (1u << i);
            }
        } else {
            if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_hook_position)) copy_fvector(g_tel->trailer_hook, a->value);
            else if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_wheel_count)) g_tel->trailer_wheel_count = min(a->value.value_u32.value, (scs_u32_t)AP_MAX_WHEELS);
            else if (!strcmp(n, SCS_TELEMETRY_CONFIG_ATTRIBUTE_wheel_position) && i < AP_MAX_WHEELS)
                copy_fvector(g_tel->trailer_wheel_pos[i], a->value);
        }
    }
    if (trailer) {   // длина прицепа: от сцепки до середины его осей
        float sum = 0.0f;
        for (uint32_t i = 0; i < g_tel->trailer_wheel_count; ++i) sum += g_tel->trailer_wheel_pos[i][2];
        g_tel->trailer_length = g_tel->trailer_wheel_count ? sum / g_tel->trailer_wheel_count - g_tel->trailer_hook[2] : 0.0f;
    }
    g_tel->config_seq++;
    write_end();
}

SCSAPI_VOID store_float(const scs_string_t UNUSED(n), const scs_u32_t UNUSED(i), const scs_value_t *const v, const scs_context_t ctx)
{
    *static_cast<float *>(ctx) = v ? v->value_float.value : 0.0f;
}
SCSAPI_VOID store_s32(const scs_string_t UNUSED(n), const scs_u32_t UNUSED(i), const scs_value_t *const v, const scs_context_t ctx)
{
    *static_cast<int32_t *>(ctx) = v ? v->value_s32.value : 0;
}
SCSAPI_VOID store_u32(const scs_string_t UNUSED(n), const scs_u32_t UNUSED(i), const scs_value_t *const v, const scs_context_t ctx)
{
    *static_cast<uint32_t *>(ctx) = v ? v->value_u32.value : 0;
}
SCSAPI_VOID store_bool(const scs_string_t UNUSED(n), const scs_u32_t UNUSED(i), const scs_value_t *const v, const scs_context_t ctx)
{
    *static_cast<uint32_t *>(ctx) = (v && v->value_bool.value) ? 1u : 0u;
}
SCSAPI_VOID store_fvector(const scs_string_t UNUSED(n), const scs_u32_t UNUSED(i), const scs_value_t *const v, const scs_context_t ctx)
{
    float *d = static_cast<float *>(ctx);
    if (v) copy_fvector(d, *v); else d[0] = d[1] = d[2] = 0.0f;
}
SCSAPI_VOID store_truck_placement(const scs_string_t UNUSED(n), const scs_u32_t UNUSED(i), const scs_value_t *const v, const scs_context_t UNUSED(ctx))
{
    if (!v || !g_tel) return;
    const scs_value_dplacement_t &p = v->value_dplacement;
    g_tel->pos[0] = p.position.x; g_tel->pos[1] = p.position.y; g_tel->pos[2] = p.position.z;
    g_tel->heading = p.orientation.heading; g_tel->pitch = p.orientation.pitch; g_tel->roll = p.orientation.roll;
}
SCSAPI_VOID store_trailer_placement(const scs_string_t UNUSED(n), const scs_u32_t UNUSED(i), const scs_value_t *const v, const scs_context_t UNUSED(ctx))
{
    if (!v || !g_tel) return;
    const scs_value_dplacement_t &p = v->value_dplacement;
    g_tel->trailer_pos[0] = p.position.x; g_tel->trailer_pos[1] = p.position.y; g_tel->trailer_pos[2] = p.position.z;
    g_tel->trailer_heading = p.orientation.heading; g_tel->trailer_pitch = p.orientation.pitch; g_tel->trailer_roll = p.orientation.roll;
}

SCSAPI_RESULT scs_telemetry_init(const scs_u32_t version, const scs_telemetry_init_params_t *const params)
{
    if (version != SCS_TELEMETRY_VERSION_1_01) return SCS_RESULT_unsupported;
    const scs_telemetry_init_params_v101_t *p = static_cast<const scs_telemetry_init_params_v101_t *>(params);
    g_log = p->common.log;
    if (strcmp(p->common.game_id, SCS_GAME_ID_EUT2) != 0) {
        log_msg(SCS_LOG_TYPE_warning, "this plugin is made for ETS2, game id is %s", p->common.game_id);
    }
    if (!open_shared()) {
        log_msg(SCS_LOG_TYPE_error, "cannot create shared memory");
        return SCS_RESULT_generic_error;
    }
    g_tel->paused = 1;

    p->register_for_event(SCS_TELEMETRY_EVENT_frame_start, on_frame_start, nullptr);
    p->register_for_event(SCS_TELEMETRY_EVENT_frame_end, on_frame_end, nullptr);
    p->register_for_event(SCS_TELEMETRY_EVENT_paused, on_pause, nullptr);
    p->register_for_event(SCS_TELEMETRY_EVENT_started, on_pause, nullptr);
    p->register_for_event(SCS_TELEMETRY_EVENT_configuration, on_config, nullptr);

    const scs_u32_t NIL = SCS_U32_NIL;
    const scs_u32_t F = SCS_TELEMETRY_CHANNEL_FLAG_none;
    ApTelemetry *t = g_tel;
    auto rf = [&](const char *name, float *dst) { p->register_for_channel(name, NIL, SCS_VALUE_TYPE_float, F, store_float, dst); };
    auto rb = [&](const char *name, uint32_t *dst) { p->register_for_channel(name, NIL, SCS_VALUE_TYPE_bool, F, store_bool, dst); };
    auto rv = [&](const char *name, float *dst) { p->register_for_channel(name, NIL, SCS_VALUE_TYPE_fvector, F, store_fvector, dst); };

    p->register_for_channel(SCS_TELEMETRY_CHANNEL_game_time, NIL, SCS_VALUE_TYPE_u32, F, store_u32, &t->game_minutes);
    rf(SCS_TELEMETRY_CHANNEL_local_scale, &t->local_scale);

    p->register_for_channel(SCS_TELEMETRY_TRUCK_CHANNEL_world_placement, NIL, SCS_VALUE_TYPE_dplacement,
                            SCS_TELEMETRY_CHANNEL_FLAG_no_value, store_truck_placement, nullptr);
    rv(SCS_TELEMETRY_TRUCK_CHANNEL_local_linear_velocity, t->lin_vel);
    rv(SCS_TELEMETRY_TRUCK_CHANNEL_local_angular_velocity, t->ang_vel);
    rv(SCS_TELEMETRY_TRUCK_CHANNEL_local_linear_acceleration, t->lin_acc);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_speed, &t->speed);
    p->register_for_channel(SCS_TELEMETRY_TRUCK_CHANNEL_engine_gear, NIL, SCS_VALUE_TYPE_s32, F, store_s32, &t->gear);
    p->register_for_channel(SCS_TELEMETRY_TRUCK_CHANNEL_displayed_gear, NIL, SCS_VALUE_TYPE_s32, F, store_s32, &t->displayed_gear);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_input_steering, &t->in_steer);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_input_throttle, &t->in_throttle);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_input_brake, &t->in_brake);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_input_clutch, &t->in_clutch);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_effective_steering, &t->eff_steer);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_effective_throttle, &t->eff_throttle);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_effective_brake, &t->eff_brake);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_effective_clutch, &t->eff_clutch);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_cruise_control, &t->cruise);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_parking_brake, &t->parking_brake);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_motor_brake, &t->motor_brake);
    p->register_for_channel(SCS_TELEMETRY_TRUCK_CHANNEL_retarder_level, NIL, SCS_VALUE_TYPE_u32, F, store_u32, &t->retarder);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_engine_enabled, &t->engine_on);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_electric_enabled, &t->electric_on);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_lblinker, &t->lblinker);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_rblinker, &t->rblinker);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_light_lblinker, &t->light_lblinker);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_light_rblinker, &t->light_rblinker);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_hazard_warning, &t->hazard);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_light_parking, &g_l_park);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_light_low_beam, &g_l_low);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_light_high_beam, &g_l_high);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_light_beacon, &g_l_beacon);
    rb(SCS_TELEMETRY_TRUCK_CHANNEL_wipers, &g_wipers);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_navigation_distance, &t->nav_distance);
    t->rest_stop_min = -1;
    p->register_for_channel(SCS_TELEMETRY_CHANNEL_next_rest_stop, NIL, SCS_VALUE_TYPE_s32, F, store_s32, &t->rest_stop_min);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_navigation_time, &t->nav_time);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_navigation_speed_limit, &t->nav_speed_limit);

    rb("trailer.0.connected", &t->trailer_connected);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_wear_engine, &t->wear_engine);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_wear_transmission, &t->wear_transmission);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_wear_cabin, &t->wear_cabin);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_wear_chassis, &t->wear_chassis);
    rf(SCS_TELEMETRY_TRUCK_CHANNEL_wear_wheels, &t->wear_wheels);
    rf("trailer.0.wear.chassis", &t->trailer_wear_chassis);
    rf("trailer.0.wear.body", &t->trailer_wear_body);
    rf("trailer.0.wear.wheels", &t->trailer_wear_wheels);
    rf("trailer.0.cargo.damage", &t->cargo_damage);
    p->register_for_channel("trailer.0.world.placement", NIL, SCS_VALUE_TYPE_dplacement,
                            SCS_TELEMETRY_CHANNEL_FLAG_no_value, store_trailer_placement, nullptr);

    log_msg(SCS_LOG_TYPE_message, "telemetry ready");
    return SCS_RESULT_ok;
}

SCSAPI_VOID scs_telemetry_shutdown(void)
{
    g_log = nullptr;
    // общую память держим до выгрузки DLL: её же использует ввод
}

// ---------------------------------------------------------------- ввод

static const ULONGLONG ALIVE_TIMEOUT_MS = 300;
static uint64_t g_last_hb = 0;
static ULONGLONG g_last_hb_tick = 0;

// Жива ли программа автопилота и просит ли она управления.
static bool control_alive()
{
    if (!g_ctl || g_ctl->magic != AP_MAGIC || g_ctl->version != AP_VERSION) return false;
    const ULONGLONG now = GetTickCount64();
    const uint64_t hb = g_ctl->heartbeat;
    if (hb != g_last_hb) { g_last_hb = hb; g_last_hb_tick = now; }
    const bool alive = g_ctl->enabled && (now - g_last_hb_tick) < ALIVE_TIMEOUT_MS;
    if (g_tel) { g_tel->control_alive = alive ? 1u : 0u; g_tel->control_heartbeat_seen = hb; }
    return alive;
}

static float clampf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

// Одно semantical-устройство: игра сама прибавляет его значения к рулю, газу и тормозу
// водителя (в выражениях управления стоит «… - semantical.steering?0», «… + semantical.aforward?0»),
// поэтому в настройках управления ничего привязывать не нужно, а клавиатура и руль водителя
// продолжают работать.
enum { IN_STEER, IN_THROTTLE, IN_BRAKE, IN_LBLINK, IN_RBLINK, IN_DRIVE, IN_PARK, IN_ACTIVATE,
       IN_LIGHTOFF, IN_LIGHTPARK, IN_LIGHTON, IN_HBLIGHT, IN_HAZARD, IN_WIPERS0, IN_WIPERS1, IN_QSAVE, IN_QLOAD, IN_COUNT };
static const scs_input_device_input_t g_inputs[IN_COUNT] = {
    {"steering",  "Steering",      SCS_VALUE_TYPE_float},
    {"aforward",  "Throttle",      SCS_VALUE_TYPE_float},
    {"abackward", "Brake",         SCS_VALUE_TYPE_float},
    {"lblinker",  "Left blinker",  SCS_VALUE_TYPE_bool},
    {"rblinker",  "Right blinker", SCS_VALUE_TYPE_bool},
    {"drive",     "Drive",         SCS_VALUE_TYPE_bool},
    {"parkingbrake", "Parking brake", SCS_VALUE_TYPE_bool},
    {"activate",  "Activate",      SCS_VALUE_TYPE_bool},
    {"lightoff",  "Lights off",    SCS_VALUE_TYPE_bool},
    {"lightpark", "Parking lights", SCS_VALUE_TYPE_bool},
    {"lighton",   "Low beam",      SCS_VALUE_TYPE_bool},
    {"hblight",   "High beam",     SCS_VALUE_TYPE_bool},
    {"flasher4way", "Hazard",      SCS_VALUE_TYPE_bool},
    {"wipers0",   "Wipers off",    SCS_VALUE_TYPE_bool},
    {"wipers1",   "Wipers slow",   SCS_VALUE_TYPE_bool},
    {"quicksave", "Quick save",    SCS_VALUE_TYPE_bool},
    {"quickload", "Quick load",    SCS_VALUE_TYPE_bool},
};
static const int AX_COUNT = 3;
static float g_axis_sent[AX_COUNT];

static const ULONGLONG BLINK_COOLDOWN_MS = 600;
static const int BTN_COUNT = IN_COUNT - IN_LBLINK;   // поворотники, «D», ручник, «действие», свет

static uint32_t g_activate_done = 0;
static uint32_t g_qsave_done = 0, g_qload_done = 0, g_qinit = 0;
static bool g_btn_down[BTN_COUNT];
static ULONGLONG g_btn_last_press[BTN_COUNT];

// Игра может забрать за кадр не все события (в 1.62 похоже, что только одно). Поэтому
// значение считается отправленным, только когда игра его забрала, а несданное уходит в
// следующем кадре. Оси идут по кругу, чтобы ни одна не «голодала», и раз в полсекунды все
// значения повторяются заново.
struct PendingEvent { scs_u32_t index; float f; bool b; };
static PendingEvent g_queue[32];
static int g_queue_len = 0;
static int g_queue_pos = 0;
static int g_rr = 0;
static unsigned g_frame_n = 0;
static const unsigned REFRESH_FRAMES = 30;

SCSAPI_VOID device_active(const scs_u8_t active, const scs_context_t UNUSED(c))
{
    if (g_tel) g_tel->device_active = active ? 1u : 0u;
}

static void build_frame_events(bool force)
{
    g_queue_len = 0;
    g_queue_pos = 0;
    if (++g_frame_n % REFRESH_FRAMES == 0) force = true;
    const bool alive = control_alive();
    const ULONGLONG now = GetTickCount64();

    // поворотники первыми (бывают редко): короткое нажатие, если состояние не совпадает с нужным
    for (int k = 0; k < 2; ++k) {
        const scs_u32_t idx = (scs_u32_t)(IN_LBLINK + k);
        if (g_btn_down[k]) {               // нажатие сдано — отпустить
            g_queue[g_queue_len++] = {idx, 0.0f, false};
            continue;
        }
        if (!alive || !g_tel) continue;
        const int32_t w = k == 0 ? g_ctl->want_lblinker : g_ctl->want_rblinker;
        if (w < 0) continue;
        const uint32_t have = k == 0 ? g_tel->lblinker : g_tel->rblinker;
        if ((uint32_t)w != have && now - g_btn_last_press[k] > BLINK_COOLDOWN_MS) {
            g_queue[g_queue_len++] = {idx, 0.0f, true};
        }
    }
    // ручник: нажать, если не в нужном положении (кнопка переключает)
    if (g_btn_down[3]) {
        g_queue[g_queue_len++] = {(scs_u32_t)IN_PARK, 0.0f, false};
    } else if (alive && g_tel && g_ctl->want_parkbrake >= 0 &&
               (uint32_t)g_ctl->want_parkbrake != (g_tel->parking_brake ? 1u : 0u) && now - g_btn_last_press[3] > 1200) {
        g_queue[g_queue_len++] = {(scs_u32_t)IN_PARK, 0.0f, true};
    }
    // «действие» (Enter): одно нажатие на каждое увеличение счётчика
    if (g_ctl && g_ctl->want_activate < g_activate_done) g_activate_done = g_ctl->want_activate;   // программу перезапустили
    if (g_btn_down[4]) {
        g_queue[g_queue_len++] = {(scs_u32_t)IN_ACTIVATE, 0.0f, false};
    } else if (g_ctl && g_ctl->magic == AP_MAGIC && g_ctl->want_activate != g_activate_done && now - g_btn_last_press[4] > 400) {
        g_queue[g_queue_len++] = {(scs_u32_t)IN_ACTIVATE, 0.0f, true};
    }
    // «D»: автопилот хочет ехать, а коробка в нейтрали (после загрузки игры так и бывает)
    if (g_btn_down[2]) {
        g_queue[g_queue_len++] = {(scs_u32_t)IN_DRIVE, 0.0f, false};
    } else if (alive && g_tel && g_ctl->want_drive == 1 && g_tel->gear <= 0 && now - g_btn_last_press[2] > 1500) {
        g_queue[g_queue_len++] = {(scs_u32_t)IN_DRIVE, 0.0f, true};
    }

    // свет: короткое нажатие нужной кнопки, пока состояние не совпадёт
    if (g_ctl && g_ctl->magic == AP_MAGIC) {
        const uint32_t haz = g_tel ? g_tel->hazard : 0u;
        g_ctl->light_state = 0x80000000u | (g_l_park ? 1u : 0u) | (g_l_low ? 2u : 0u) | (g_l_high ? 4u : 0u) |
                             (g_l_beacon ? 8u : 0u) | (g_wipers ? 16u : 0u) | (haz ? 32u : 0u);
    }
    auto button = [&](int in, bool need, ULONGLONG cooldown) {
        const int k = in - IN_LBLINK;
        if (g_btn_down[k]) { g_queue[g_queue_len++] = {(scs_u32_t)in, 0.0f, false}; return; }
        if (need && now - g_btn_last_press[k] > cooldown) g_queue[g_queue_len++] = {(scs_u32_t)in, 0.0f, true};
    };
    // быстрое сохранение / загрузка: одно нажатие на каждое увеличение счётчика (ремонт из меню)
    if (g_ctl && g_ctl->magic == AP_MAGIC) {
        if (!g_qinit || g_ctl->want_quicksave < g_qsave_done || g_ctl->want_quickload < g_qload_done) {
            g_qsave_done = g_ctl->want_quicksave; g_qload_done = g_ctl->want_quickload; g_qinit = 1;
        }
        button(IN_QSAVE, g_ctl->want_quicksave != g_qsave_done, 1500);
        button(IN_QLOAD, g_ctl->want_quickload != g_qload_done && !g_btn_down[IN_QSAVE - IN_LBLINK], 1500);
    }
    {
        const bool ok = alive && g_tel;
        const uint32_t wl = ok ? g_ctl->want_lights : 0u, wh = ok ? g_ctl->want_highbeam : 0u;
        const uint32_t wz = ok ? g_ctl->want_hazard : 0u, ww = ok ? g_ctl->want_wipers : 0u;
        button(IN_LIGHTOFF,  wl == 1 && (g_l_park || g_l_low), 900);
        button(IN_LIGHTPARK, wl == 2 && (!g_l_park || g_l_low), 900);
        button(IN_LIGHTON,   wl == 3 && !g_l_low, 900);
        button(IN_HBLIGHT,   (wh == 1 && g_l_high) || (wh == 2 && !g_l_high && g_l_low), 1200);
        button(IN_HAZARD,    ok && ((wz == 1 && g_tel->hazard) || (wz == 2 && !g_tel->hazard)), 1200);
        button(IN_WIPERS0,   ww == 1 && g_wipers, 1200);
        button(IN_WIPERS1,   ww == 2 && !g_wipers, 1200);
    }

    // оси; руль в выражении игры вычитается, поэтому шлём с минусом — тогда «+» значит влево,
    // как у truck.input.steering
    float want[AX_COUNT] = {0.0f, 0.0f, 0.0f};
    if (alive) {
        want[0] = -clampf(g_ctl->steering, -1.0f, 1.0f);
        want[1] = clampf(g_ctl->throttle, 0.0f, 1.0f);
        want[2] = clampf(g_ctl->brake, 0.0f, 1.0f);
    }
    g_rr = (g_rr + 1) % AX_COUNT;
    for (int k = 0; k < AX_COUNT; ++k) {
        const int i = (g_rr + k) % AX_COUNT;
        if (force || fabsf(want[i] - g_axis_sent[i]) > 1e-5f) {
            g_queue[g_queue_len++] = {(scs_u32_t)i, want[i], false};
        }
    }
}

SCSAPI_RESULT device_event(scs_input_event_t *const ev, const scs_u32_t flags, const scs_context_t UNUSED(c))
{
    if (flags & SCS_INPUT_EVENT_CALLBACK_FLAG_first_in_frame) {
        build_frame_events((flags & SCS_INPUT_EVENT_CALLBACK_FLAG_first_after_activation) != 0);
    }
    if (g_queue_pos >= g_queue_len) return SCS_RESULT_not_found;
    const PendingEvent e = g_queue[g_queue_pos++];
    ev->input_index = e.index;
    if (e.index < (scs_u32_t)AX_COUNT) {
        ev->value_float.value = e.f;
        g_axis_sent[e.index] = e.f;        // игра забрала — теперь это её значение
    } else {
        ev->value_bool.value = e.b ? 1 : 0;
        const int k = (int)e.index - IN_LBLINK;
        if (e.b) {
            g_btn_down[k] = true; g_btn_last_press[k] = GetTickCount64();
            if (e.index == IN_ACTIVATE && g_ctl) { g_activate_done = g_ctl->want_activate; if (g_tel) g_tel->activate_sent++; }
            if (e.index == IN_QSAVE && g_ctl) { g_qsave_done = g_ctl->want_quicksave; if (g_tel) g_tel->quicksave_sent++; }
            if (e.index == IN_QLOAD && g_ctl) { g_qload_done = g_ctl->want_quickload; if (g_tel) g_tel->quickload_sent++; }
        }
        else g_btn_down[k] = false;
    }
    if (g_tel) g_tel->events_sent++;
    return SCS_RESULT_ok;
}

SCSAPI_RESULT scs_input_init(const scs_u32_t version, const scs_input_init_params_t *const params)
{
    if (version != SCS_INPUT_VERSION_1_00) return SCS_RESULT_unsupported;
    const scs_input_init_params_v100_t *p = static_cast<const scs_input_init_params_v100_t *>(params);
    if (!g_log) g_log = p->common.log;
    if (!open_shared()) {
        p->common.log(SCS_LOG_TYPE_error, "[ets2ap] cannot create shared memory");
        return SCS_RESULT_generic_error;
    }
    scs_input_device_t dev;
    memset(&dev, 0, sizeof(dev));
    dev.name = "ets2ap";
    dev.display_name = "ETS2 Autopilot";
    dev.type = SCS_INPUT_DEVICE_TYPE_semantical;
    dev.input_count = IN_COUNT;
    dev.inputs = g_inputs;
    dev.input_active_callback = device_active;
    dev.input_event_callback = device_event;
    if (p->register_device(&dev) != SCS_RESULT_ok) {
        p->common.log(SCS_LOG_TYPE_error, "[ets2ap] cannot register input device");
        return SCS_RESULT_generic_error;
    }
    p->common.log(SCS_LOG_TYPE_message, "[ets2ap] input ready");
    return SCS_RESULT_ok;
}

SCSAPI_VOID scs_input_shutdown(void) {}

BOOL APIENTRY DllMain(HMODULE, DWORD reason, LPVOID)
{
    if (reason == DLL_PROCESS_DETACH) close_shared();
    return TRUE;
}
