#pragma once
#include "include/cef_render_handler.h"
#include "common/browser_callbacks.h"
#include "common/gpu_mapper.h"

/*
# RenderHandler

Handles CEF paint callbacks (both software CPU and GPU accelerated paths).
For accelerated frames, copies CEF's transient shared texture into the
browser's persistent VRAM destination texture synchronously inside
OnAcceleratedPaint before returning, then notifies Python with the persistent
OpenGL texture ID and dimensions.
*/
class RenderHandler : public CefRenderHandler {
public:
    int width_  = 800;
    int height_ = 600;
    float device_scale_factor_ = 1.0f;

    RenderHandler(BrowserCallbacks* cb, GpuTextureBridge* gpu_bridge);

    void GetViewRect(CefRefPtr<CefBrowser> browser, CefRect& rect) override;
    bool GetScreenInfo(CefRefPtr<CefBrowser> browser, CefScreenInfo& screen_info) override;

    void OnPaint(CefRefPtr<CefBrowser> browser,
                 PaintElementType type,
                 const RectList& dirtyRects,
                 const void* buffer,
                 int width, int height) override;

    void OnAcceleratedPaint(CefRefPtr<CefBrowser> browser,
                            CefRenderHandler::PaintElementType type,
                            const CefRenderHandler::RectList& dirtyRects,
                            const CefAcceleratedPaintInfo& info) override;

    IMPLEMENT_REFCOUNTING(RenderHandler);

private:
    BrowserCallbacks* cb_;
    GpuTextureBridge* gpu_bridge_;
};
