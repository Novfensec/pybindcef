#include "handlers/include/render_handler.h"
#include "common/identifiers.h"
#include <algorithm>

RenderHandler::RenderHandler(BrowserCallbacks *cb, GpuTextureBridge *gpu_bridge)
    : cb_(cb), gpu_bridge_(gpu_bridge) {}

void RenderHandler::GetViewRect(CefRefPtr<CefBrowser> browser, CefRect &rect)
{
    rect = CefRect(0, 0, width_, height_);
}

bool RenderHandler::GetScreenInfo(CefRefPtr<CefBrowser> browser,
                                  CefScreenInfo &screen_info)
{
    screen_info.device_scale_factor = device_scale_factor_;
    screen_info.rect = CefRect(0, 0, width_, height_);
    screen_info.available_rect = screen_info.rect;
    return true;
}

void RenderHandler::OnPaint(CefRefPtr<CefBrowser> browser,
                            PaintElementType type,
                            const RectList &dirtyRects,
                            const void *buffer,
                            int width, int height)
{
    if (!cb_ || !cb_->on_cpu_paint || !buffer)
        return;

    py::gil_scoped_acquire acquire;
    size_t size = static_cast<size_t>(width) * height * 4;

    // Zero-copy memoryview over CEF's buffer (readonly=false for Kivy compat).
    py::memoryview data = py::memoryview::from_memory(
        const_cast<void *>(buffer), size, false);

    // Build the list of dirty rectangles as Python tuples (x, y, w, h).
    py::list rects;
    for (const auto &r : dirtyRects)
        rects.append(py::make_tuple(r.x, r.y, r.width, r.height));

    cb_->on_cpu_paint(data, width, height, rects);
}

void RenderHandler::OnAcceleratedPaint(CefRefPtr<CefBrowser> browser,
                                       CefRenderHandler::PaintElementType type,
                                       const CefRenderHandler::RectList &dirtyRects,
                                       const CefAcceleratedPaintInfo &info)
{
    if (!cb_ || !gpu_bridge_)
        return;

    // Do not overwrite the main browser texture with PET_POPUP frames.
    if (type != PET_VIEW)
        return;

    GpuPaintFrameInfo frame;
#if defined(_WIN32)
    frame.handle_id = static_cast<uint64_t>(reinterpret_cast<uintptr_t>(info.shared_texture_handle));
#elif defined(__APPLE__)
    frame.handle_id = static_cast<uint64_t>(reinterpret_cast<uintptr_t>(info.shared_texture_io_surface));
#elif defined(__linux__)
    const int max_planes = std::min(
        static_cast<int>(info.plane_count),
        std::min(kMaxDmaBufPlanes, static_cast<int>(sizeof(info.planes) / sizeof(info.planes[0]))));
    frame.plane_count = max_planes;
    frame.modifier = info.modifier;
    for (int i = 0; i < max_planes; ++i)
    {
        frame.planes[i].fd = info.planes[i].fd;
        frame.planes[i].stride = info.planes[i].stride;
        frame.planes[i].offset = info.planes[i].offset;
    }
    if (max_planes > 0)
        frame.handle_id = static_cast<uint64_t>(info.planes[0].fd);
#endif
    frame.view_w = width_;
    frame.view_h = height_;
    frame.format = static_cast<int>(info.format);
    if (info.extra.size >= sizeof(cef_accelerated_paint_info_common_t))
    {
        frame.coded_w = info.extra.coded_size.width;
        frame.coded_h = info.extra.coded_size.height;
        frame.content_x = info.extra.content_rect.x;
        frame.content_y = info.extra.content_rect.y;
        frame.content_w = info.extra.content_rect.width;
        frame.content_h = info.extra.content_rect.height;
    }

    // Reopen the handle and copy into our persistent VRAM destination texture
    // synchronously before returning so CEF can safely recycle its pool handle.
    if (!gpu_bridge_->copy_accelerated_frame(frame))
        return;

    if (!cb_->on_gpu_paint)
        return;

    py::gil_scoped_acquire acquire;
    const uint64_t gl_tex_id = static_cast<uint64_t>(gpu_bridge_->gl_texture_id());
    const int w = gpu_bridge_->width();
    const int h = gpu_bridge_->height();
    cb_->on_gpu_paint(gl_tex_id, w > 0 ? w : width_, h > 0 ? h : height_);
}
