// Общая память между плагином в игре и программой автопилота.
// Раскладку повторяет autopilot/bridge.py — менять только вместе с ним.
#pragma once
#include <stdint.h>

#define AP_TELEMETRY_NAME L"Local\\ETS2AP_Telemetry"
#define AP_CONTROL_NAME   L"Local\\ETS2AP_Control"
#define AP_MAGIC   0x50415445u  // "ETAP"
#define AP_VERSION 2u
#define AP_MAX_WHEELS 16

#pragma pack(push, 8)
struct ApTelemetry {
    uint32_t magic;
    uint32_t version;
    volatile uint32_t seq;         // нечётное — идёт запись
    uint32_t paused;
    uint64_t frame;
    uint64_t sim_time_us;          // время симуляции
    uint32_t game_minutes;         // игровое время
    float    local_scale;

    // тягач
    double   pos[3];               // x, y (высота), z
    float    heading, pitch, roll; // в оборотах [0..1)
    float    lin_vel[3];           // в системе координат тягача
    float    ang_vel[3];
    float    lin_acc[3];
    float    speed;                // м/с, отрицательная назад
    int32_t  gear;
    int32_t  displayed_gear;
    float    in_steer, in_throttle, in_brake, in_clutch;
    float    eff_steer, eff_throttle, eff_brake, eff_clutch;
    float    cruise;               // м/с, 0 — выключен
    uint32_t parking_brake;
    uint32_t motor_brake;
    uint32_t retarder;
    uint32_t engine_on;
    uint32_t electric_on;
    uint32_t lblinker, rblinker;   // включён ли поворотник (логически)
    uint32_t light_lblinker, light_rblinker;
    uint32_t hazard;
    float    nav_distance;         // м до цели
    float    nav_time;             // с до цели
    float    nav_speed_limit;      // м/с, 0 — нет данных

    // настройка тягача
    uint32_t config_seq;           // растёт при каждой смене настройки
    float    cabin_pos[3];
    float    head_pos[3];
    float    hook_pos[3];
    uint32_t wheel_count;
    float    wheel_pos[AP_MAX_WHEELS][3];
    float    wheel_radius[AP_MAX_WHEELS];
    uint32_t wheel_steerable_mask;
    uint32_t _pad0;

    // первый прицеп
    uint32_t trailer_connected;
    uint32_t trailer_wheel_count;
    double   trailer_pos[3];
    float    trailer_heading, trailer_pitch, trailer_roll;
    float    trailer_hook[3];
    float    trailer_wheel_pos[AP_MAX_WHEELS][3];

    // текущий заказ
    uint32_t job_seq;              // растёт при смене заказа
    uint32_t job_active;
    char     dest_city[32];        // id города, напр. "berlin"
    char     dest_company[32];     // id компании, напр. "tradeaux"
    float    trailer_length;       // от сцепки до осей прицепа, м (0 — без прицепа)
    uint32_t events_sent;          // сколько событий ввода игра забрала (диагностика)

    // обратная связь по управлению
    uint32_t device_active;        // игра опрашивает наше устройство
    uint32_t control_alive;        // программа автопилота жива и включена
    uint64_t control_heartbeat_seen;

    // отдых
    int32_t  rest_stop_min;        // игровых минут до обязательного отдыха (rest.stop)
    uint32_t activate_sent;        // сколько раз нажали «действие» (Enter)

    // износ и поломки 0..1 (25.11, ремонт из меню)
    float    wear_engine, wear_transmission, wear_cabin, wear_chassis, wear_wheels;
    float    trailer_wear_chassis, trailer_wear_body, trailer_wear_wheels, cargo_damage;
    uint32_t quicksave_sent, quickload_sent;
};

struct ApControl {
    uint32_t magic;
    uint32_t version;
    volatile uint64_t heartbeat;   // программа увеличивает каждый такт
    uint32_t enabled;              // 0 — плагин отдаёт нули
    float    steering;             // -1..1, как truck.input.steering (+ = влево)
    float    throttle;             // 0..1
    float    brake;                // 0..1
    int32_t  want_lblinker;        // -1 — не трогать, 0/1 — нужное состояние
    int32_t  want_rblinker;
    int32_t  want_drive;           // 1 — включить D на автомате, если стоит нейтраль
    int32_t  want_parkbrake;       // -1 не трогать, 0/1 — нужное состояние ручника
    uint32_t want_activate;        // растёт — нажать «действие» (Enter) один раз
    // свет (0 — не трогать): фары 1 выкл / 2 габариты / 3 ближний; дальний, аварийка, дворники 1 выкл / 2 вкл
    uint32_t want_lights;
    uint32_t want_highbeam;
    uint32_t want_hazard;
    uint32_t want_wipers;
    // пишет плагин: бит 0 габариты, 1 ближний, 2 дальний, 3 маячки, 4 дворники, 5 аварийка; бит 31 — плагин умеет свет
    volatile uint32_t light_state;
    uint32_t want_quicksave;       // растёт — быстрое сохранение один раз
    uint32_t want_quickload;       // растёт — быстрая загрузка один раз
};
#pragma pack(pop)
