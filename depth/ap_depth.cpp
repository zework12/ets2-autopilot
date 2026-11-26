// Дополнение ReShade для автопилота ETS2: после эффектов копирует текстуру ApDepthOut
// (480x270, R32F, сырая глубина) из ApDepth.fx в общую память Local\ETS2AP_Depth.
// Чтение с видеокарты через два промежуточных буфера по очереди, чтобы не ждать GPU.

#define RESHADE_ADDON_IMPL
#include <windows.h>
#include <cstring>
#include <cstdint>
#include "reshade.hpp"

using namespace reshade::api;

extern "C" __declspec(dllexport) const char *NAME = "ETS2 Autopilot depth";
extern "C" __declspec(dllexport) const char *DESCRIPTION = "Copies a small depth map to shared memory for the ETS2 autopilot.";

#pragma pack(push, 8)
struct DepthShared {
    uint32_t magic;          // 'APDP'
    uint32_t version;
    volatile uint32_t seq;   // нечётное — идёт запись
    uint32_t width, height;
    uint32_t status;         // 0 ок, 1 нет эффекта, 2 нет текстуры, 3 ошибка копии
    uint64_t frame;
    uint64_t qpc;            // QueryPerformanceCounter в момент копии
    uint32_t backbuffer_w, backbuffer_h;
    uint32_t _pad[6];
    float    depth[480 * 270];
};
#pragma pack(pop)

static const uint32_t W = 480, H = 270;
static HANDLE g_map = nullptr;
static DepthShared *g_sh = nullptr;
static resource g_staging[2] = {};
static bool g_pending[2] = {};
static uint64_t g_frame = 0;

static void open_shared()
{
    if (g_sh) return;
    g_map = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, sizeof(DepthShared), L"Local\\ETS2AP_Depth");
    if (!g_map) return;
    g_sh = static_cast<DepthShared *>(MapViewOfFile(g_map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(DepthShared)));
    if (g_sh) {
        std::memset(g_sh, 0, sizeof(DepthShared));
        g_sh->magic = 0x50445041u;   // "APDP"
        g_sh->version = 1;
        g_sh->width = W;
        g_sh->height = H;
    }
}

static void destroy_staging(device *dev)
{
    for (int i = 0; i < 2; ++i) {
        if (g_staging[i].handle != 0) dev->destroy_resource(g_staging[i]);
        g_staging[i] = {};
        g_pending[i] = false;
    }
}

static void on_destroy_device(device *dev) { destroy_staging(dev); }

static void on_finish_effects(effect_runtime *runtime, command_list *cmd_list, resource_view, resource_view)
{
    open_shared();
    if (!g_sh) return;
    device *dev = runtime->get_device();
    const effect_texture_variable var = runtime->find_texture_variable("ApDepth.fx", "ApDepthOut");
    if (var.handle == 0) { g_sh->status = 1; return; }
    resource_view srv = {}, srv_srgb = {};
    runtime->get_texture_binding(var, &srv, &srv_srgb);
    if (srv.handle == 0) { g_sh->status = 2; return; }
    const resource src = dev->get_resource_from_view(srv);
    if (src.handle == 0) { g_sh->status = 2; return; }

    const int cur = static_cast<int>(g_frame & 1), prev = cur ^ 1;
    for (int i = 0; i < 2; ++i) {
        if (g_staging[i].handle == 0) {
            resource_desc d(W, H, 1, 1, format::r32_float, 1, memory_heap::readback, resource_usage::copy_dest);
            if (!dev->create_resource(d, nullptr, resource_usage::copy_dest, &g_staging[i])) { g_sh->status = 3; return; }
        }
    }
    // скопировать текущий кадр в свой буфер
    cmd_list->barrier(src, resource_usage::shader_resource, resource_usage::copy_source);
    cmd_list->copy_resource(src, g_staging[cur]);
    cmd_list->barrier(src, resource_usage::copy_source, resource_usage::shader_resource);
    g_pending[cur] = true;

    // прочитать прошлый кадр (он уже готов)
    if (g_pending[prev]) {
        subresource_data data = {};
        if (dev->map_texture_region(g_staging[prev], 0, nullptr, map_access::read_only, &data)) {
            g_sh->seq++;
            const uint8_t *row = static_cast<const uint8_t *>(data.data);
            for (uint32_t y = 0; y < H; ++y)
                std::memcpy(&g_sh->depth[y * W], row + size_t(y) * data.row_pitch, W * sizeof(float));
            LARGE_INTEGER q; QueryPerformanceCounter(&q);
            g_sh->qpc = static_cast<uint64_t>(q.QuadPart);
            g_sh->frame = g_frame;
            uint32_t bw = 0, bh = 0;
            runtime->get_screenshot_width_and_height(&bw, &bh);
            g_sh->backbuffer_w = bw;
            g_sh->backbuffer_h = bh;
            g_sh->status = 0;
            g_sh->seq++;
            dev->unmap_texture_region(g_staging[prev], 0);
        }
        g_pending[prev] = false;
    }
    ++g_frame;
}

BOOL APIENTRY DllMain(HMODULE hmod, DWORD reason, LPVOID)
{
    switch (reason) {
    case DLL_PROCESS_ATTACH:
        if (!reshade::register_addon(hmod)) return FALSE;
        reshade::register_event<reshade::addon_event::reshade_finish_effects>(on_finish_effects);
        reshade::register_event<reshade::addon_event::destroy_device>(on_destroy_device);
        break;
    case DLL_PROCESS_DETACH:
        reshade::unregister_addon(hmod);
        if (g_sh) UnmapViewOfFile(g_sh);
        if (g_map) CloseHandle(g_map);
        break;
    }
    return TRUE;
}
