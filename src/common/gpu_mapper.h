#pragma once
#include <stdint.h>

static constexpr int kMaxDmaBufPlanes = 4;
static constexpr uint64_t kDrmFormatModInvalid = 0x00ffffffffffffffULL;

struct DmaBufPlane
{
    int fd = -1;
    uint32_t stride = 0;
    uint64_t offset = 0;
};

struct GpuPaintFrameInfo
{
    uint64_t handle_id = 0;
    int format = 0; // cef_color_type_t (0 = RGBA_8888, 1 = BGRA_8888)
    int content_x = 0;
    int content_y = 0;
    int content_w = 0;
    int content_h = 0;
    int coded_w = 0;
    int coded_h = 0;
    int view_w = 0;
    int view_h = 0;

    // Linux DMA-BUF plane metadata (unused on Windows/macOS).
    int plane_count = 0;
    uint64_t modifier = kDrmFormatModInvalid;
    DmaBufPlane planes[kMaxDmaBufPlanes];
};

class GpuTextureBridge
{
public:
    GpuTextureBridge();
    ~GpuTextureBridge();

    GpuTextureBridge(const GpuTextureBridge &) = delete;
    GpuTextureBridge &operator=(const GpuTextureBridge &) = delete;

    // Bind a caller-owned persistent OpenGL texture ID (e.g. Kivy Texture.id).
    // Passing 0 switches to a persistent OpenGL texture ID owned by pybindcef.
    bool bind_gl_texture(uint32_t tex_id);

    // Synchronously import CEF's transient shared texture handle / DMA-BUF,
    // copy its contents into the single persistent VRAM destination texture,
    // flush the GPU queue, and release our temporary import wrapper so
    // Chromium can recycle the buffer on return.
    bool copy_accelerated_frame(const GpuPaintFrameInfo &info);

    // Lock / unlock the persistent destination texture for OpenGL sampling.
    bool lock_for_gl();
    bool unlock_for_gl();

    // Release all per-browser GPU interop state.
    // Call before deleting an externally-owned OpenGL texture ID.
    void release();

    uint32_t gl_texture_id() const;
    int width() const;
    int height() const;

private:
    struct Impl;
    Impl *impl_;
};

// Initialize shared platform GPU state (safe to call multiple times).
bool init_graphics_bridge();

// Returns true if hardware-accelerated shared-texture interop is usable on the
// currently active OpenGL context.
bool is_gpu_interop_supported();
