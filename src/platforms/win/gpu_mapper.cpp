#include "common/gpu_mapper.h"

#include <windows.h>
#include <d3d11.h>
#include <d3d11_1.h>
#include <d3d10.h>
#include <GL/gl.h>

#include <algorithm>
#include <iostream>
#include <mutex>
#include <unordered_map>

#ifndef GL_TEXTURE_BINDING_2D
#define GL_TEXTURE_BINDING_2D 0x8069
#endif
#ifndef GL_CLAMP_TO_EDGE
#define GL_CLAMP_TO_EDGE 0x812F
#endif
#ifndef WGL_ACCESS_READ_ONLY_NV
#define WGL_ACCESS_READ_ONLY_NV 0x0000
#endif

// Matches cef_color_type_t in include/internal/cef_types_color.h
namespace
{
constexpr int kCefColorTypeRGBA8888 = 0;
constexpr int kCefColorTypeBGRA8888 = 1;

typedef HANDLE(WINAPI *PFNWGLDXOPENDEVICENVPROC)(void *dxDevice);
typedef BOOL(WINAPI *PFNWGLDXCLOSEDEVICENVPROC)(HANDLE hDevice);
typedef HANDLE(WINAPI *PFNWGLDXREGISTEROBJECTNVPROC)(HANDLE hDevice, void *dxObject, GLuint name, GLenum type, GLenum access);
typedef BOOL(WINAPI *PFNWGLDXLOCKOBJECTSNVPROC)(HANDLE hDevice, GLint count, HANDLE *hObjects);
typedef BOOL(WINAPI *PFNWGLDXUNLOCKOBJECTSNVPROC)(HANDLE hDevice, GLint count, HANDLE *hObjects);
typedef BOOL(WINAPI *PFNWGLDXUNREGISTEROBJECTNVPROC)(HANDLE hDevice, HANDLE hObject);

struct WglInteropProcs
{
    PFNWGLDXOPENDEVICENVPROC open_device = nullptr;
    PFNWGLDXCLOSEDEVICENVPROC close_device = nullptr;
    PFNWGLDXREGISTEROBJECTNVPROC register_object = nullptr;
    PFNWGLDXUNREGISTEROBJECTNVPROC unregister_object = nullptr;
    PFNWGLDXLOCKOBJECTSNVPROC lock_objects = nullptr;
    PFNWGLDXUNLOCKOBJECTSNVPROC unlock_objects = nullptr;

    bool is_valid() const
    {
        return open_device && close_device && register_object &&
               unregister_object && lock_objects && unlock_objects;
    }
};

struct GlContextInterop
{
    HANDLE interop_device = nullptr;
    WglInteropProcs procs;
    int ref_count = 0;
};

struct SharedD3D11
{
    std::mutex mutex;
    ID3D11Device *device = nullptr;
    ID3D11Device1 *device1 = nullptr;
    ID3D11DeviceContext *context = nullptr;
    bool init_attempted = false;
    std::unordered_map<HGLRC, GlContextInterop> gl_contexts;
};

SharedD3D11 g_shared;

bool ensure_d3d11_locked()
{
    if (g_shared.device && g_shared.context)
        return true;
    if (g_shared.init_attempted)
        return false;

    g_shared.init_attempted = true;

    const UINT creation_flags = D3D11_CREATE_DEVICE_BGRA_SUPPORT;
    const D3D_FEATURE_LEVEL levels_11_1[] = {
        D3D_FEATURE_LEVEL_11_1,
        D3D_FEATURE_LEVEL_11_0,
    };
    D3D_FEATURE_LEVEL out_level = D3D_FEATURE_LEVEL_11_0;

    HRESULT hr = D3D11CreateDevice(
        nullptr,
        D3D_DRIVER_TYPE_HARDWARE,
        nullptr,
        creation_flags,
        levels_11_1,
        2,
        D3D11_SDK_VERSION,
        &g_shared.device,
        &out_level,
        &g_shared.context);

    if (FAILED(hr))
    {
        const D3D_FEATURE_LEVEL levels_11_0[] = {D3D_FEATURE_LEVEL_11_0};
        hr = D3D11CreateDevice(
            nullptr,
            D3D_DRIVER_TYPE_HARDWARE,
            nullptr,
            creation_flags,
            levels_11_0,
            1,
            D3D11_SDK_VERSION,
            &g_shared.device,
            &out_level,
            &g_shared.context);
    }

    if (FAILED(hr) || !g_shared.device || !g_shared.context)
    {
        std::cout << "[GPU Bridge] Failed to create D3D11 device. HRESULT: 0x"
                  << std::hex << hr << std::dec << std::endl;
        if (g_shared.context)
        {
            g_shared.context->Release();
            g_shared.context = nullptr;
        }
        if (g_shared.device)
        {
            g_shared.device->Release();
            g_shared.device = nullptr;
        }
        return false;
    }

    g_shared.device->QueryInterface(__uuidof(ID3D11Device1), reinterpret_cast<void **>(&g_shared.device1));

    // Allow safe cross-thread D3D11 access if a host calls resize/release from
    // another thread than the message pump.
    ID3D10Multithread *mt = nullptr;
    if (SUCCEEDED(g_shared.device->QueryInterface(__uuidof(ID3D10Multithread), reinterpret_cast<void **>(&mt))) && mt)
    {
        mt->SetMultithreadProtected(TRUE);
        mt->Release();
    }

    return true;
}

bool load_wgl_interop_procs(WglInteropProcs &procs)
{
    procs.open_device = reinterpret_cast<PFNWGLDXOPENDEVICENVPROC>(wglGetProcAddress("wglDXOpenDeviceNV"));
    procs.close_device = reinterpret_cast<PFNWGLDXCLOSEDEVICENVPROC>(wglGetProcAddress("wglDXCloseDeviceNV"));
    procs.register_object = reinterpret_cast<PFNWGLDXREGISTEROBJECTNVPROC>(wglGetProcAddress("wglDXRegisterObjectNV"));
    procs.unregister_object = reinterpret_cast<PFNWGLDXUNREGISTEROBJECTNVPROC>(wglGetProcAddress("wglDXUnregisterObjectNV"));
    procs.lock_objects = reinterpret_cast<PFNWGLDXLOCKOBJECTSNVPROC>(wglGetProcAddress("wglDXLockObjectsNV"));
    procs.unlock_objects = reinterpret_cast<PFNWGLDXUNLOCKOBJECTSNVPROC>(wglGetProcAddress("wglDXUnlockObjectsNV"));
    return procs.is_valid();
}

bool acquire_gl_context_interop(HGLRC ctx, GlContextInterop &out)
{
    if (!ctx)
        return false;

    std::lock_guard<std::mutex> lock(g_shared.mutex);
    if (!ensure_d3d11_locked())
        return false;

    auto it = g_shared.gl_contexts.find(ctx);
    if (it != g_shared.gl_contexts.end())
    {
        it->second.ref_count++;
        out = it->second;
        return true;
    }

    WglInteropProcs procs;
    if (!load_wgl_interop_procs(procs))
    {
        std::cout << "[GPU Bridge] WGL_NV_DX_interop extensions not available on this OpenGL driver." << std::endl;
        return false;
    }

    HANDLE interop_dev = procs.open_device(g_shared.device);
    if (!interop_dev)
    {
        std::cout << "[GPU Bridge] wglDXOpenDeviceNV failed for current OpenGL context." << std::endl;
        return false;
    }

    GlContextInterop entry;
    entry.interop_device = interop_dev;
    entry.procs = procs;
    entry.ref_count = 1;
    auto [inserted, _] = g_shared.gl_contexts.emplace(ctx, entry);
    out = inserted->second;
    return true;
}

void release_gl_context_interop(HGLRC ctx, HGLRC current_ctx)
{
    if (!ctx)
        return;

    HANDLE to_close = nullptr;
    PFNWGLDXCLOSEDEVICENVPROC close_fn = nullptr;

    {
        std::lock_guard<std::mutex> lock(g_shared.mutex);
        auto it = g_shared.gl_contexts.find(ctx);
        if (it == g_shared.gl_contexts.end())
            return;

        it->second.ref_count--;
        if (it->second.ref_count <= 0)
        {
            to_close = it->second.interop_device;
            close_fn = it->second.procs.close_device;
            g_shared.gl_contexts.erase(it);
        }
    }

    if (to_close && close_fn && current_ctx == ctx)
    {
        close_fn(to_close);
    }
}

DXGI_FORMAT normalize_dst_format(DXGI_FORMAT src_format, int cef_format)
{
    switch (src_format)
    {
    case DXGI_FORMAT_B8G8R8A8_UNORM:
    case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB:
    case DXGI_FORMAT_B8G8R8A8_TYPELESS:
        return DXGI_FORMAT_B8G8R8A8_UNORM;
    case DXGI_FORMAT_R8G8B8A8_UNORM:
    case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB:
    case DXGI_FORMAT_R8G8B8A8_TYPELESS:
        return DXGI_FORMAT_R8G8B8A8_UNORM;
    case DXGI_FORMAT_UNKNOWN:
        return (cef_format == kCefColorTypeRGBA8888)
                   ? DXGI_FORMAT_R8G8B8A8_UNORM
                   : DXGI_FORMAT_B8G8R8A8_UNORM;
    default:
        return src_format;
    }
}

ID3D11Texture2D *create_persistent_texture(int width, int height, DXGI_FORMAT format)
{
    ID3D11Device *device = nullptr;
    {
        std::lock_guard<std::mutex> lock(g_shared.mutex);
        if (!ensure_d3d11_locked())
            return nullptr;
        device = g_shared.device;
    }

    D3D11_TEXTURE2D_DESC desc = {};
    desc.Width = static_cast<UINT>(width);
    desc.Height = static_cast<UINT>(height);
    desc.MipLevels = 1;
    desc.ArraySize = 1;
    desc.Format = format;
    desc.SampleDesc.Count = 1;
    desc.SampleDesc.Quality = 0;
    desc.Usage = D3D11_USAGE_DEFAULT;
    // Include RENDER_TARGET alongside SHADER_RESOURCE for broad WGL_NV_DX_interop2 compatibility.
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET;
    desc.CPUAccessFlags = 0;
    desc.MiscFlags = 0; // App-owned local VRAM texture; never needs sharing flags.

    ID3D11Texture2D *tex = nullptr;
    HRESULT hr = device->CreateTexture2D(&desc, nullptr, &tex);
    if (FAILED(hr) || !tex)
    {
        std::cout << "[GPU Bridge] CreateTexture2D(" << width << "x" << height
                  << ") failed. HRESULT: 0x" << std::hex << hr << std::dec << std::endl;
        return nullptr;
    }
    return tex;
}

void configure_gl_texture_params(GLuint tex_id)
{
    GLint prev_tex = 0;
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &prev_tex);
    glBindTexture(GL_TEXTURE_2D, tex_id);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glBindTexture(GL_TEXTURE_2D, static_cast<GLuint>(prev_tex));
}

} // namespace

struct GpuTextureBridge::Impl
{
    // Single persistent VRAM destination texture currently registered with OpenGL
    // (or waiting to be registered on the next GL-context call).
    ID3D11Texture2D *dst_tex = nullptr;
    int dst_w = 0;
    int dst_h = 0;
    DXGI_FORMAT dst_format = DXGI_FORMAT_UNKNOWN;

    // Staging slot used ONLY when a resize occurs while no owning GL context is
    // current (e.g. PyQt6 QTimer pumping do_work() outside paintGL()). Keeps
    // dst_tex alive until wglDXUnregisterObjectNV can safely run on gl_ctx.
    ID3D11Texture2D *pending_dst_tex = nullptr;
    int pending_dst_w = 0;
    int pending_dst_h = 0;
    DXGI_FORMAT pending_dst_format = DXGI_FORMAT_UNKNOWN;

    // Persistent OpenGL texture ID — stays constant across frames AND resizes.
    GLuint gl_tex_id = 0;
    bool owns_gl_tex = false;

    HGLRC gl_ctx = nullptr;
    HANDLE interop_device = nullptr;
    WglInteropProcs procs;
    HANDLE interop_obj = nullptr;
    bool gl_locked = false;
    bool params_configured = false;

    uint32_t error_logs = 0;

    void log_error_once_in_a_while(const char *msg, HRESULT hr = S_OK)
    {
        if (error_logs < 5)
        {
            std::cout << "[GPU Bridge] " << msg;
            if (hr != S_OK)
                std::cout << " HRESULT: 0x" << std::hex << hr << std::dec;
            std::cout << std::endl;
            error_logs++;
        }
    }

    bool unlock_internal(HGLRC current_ctx)
    {
        if (!gl_locked)
            return true;
        if (!interop_device || !interop_obj || !procs.unlock_objects || current_ctx != gl_ctx)
            return false;
        if (!procs.unlock_objects(interop_device, 1, &interop_obj))
        {
            log_error_once_in_a_while("wglDXUnlockObjectsNV failed.");
            return false;
        }
        gl_locked = false;
        return true;
    }

    void unregister_internal(HGLRC current_ctx)
    {
        if (interop_obj)
        {
            if (current_ctx == gl_ctx && interop_device && procs.unregister_object)
            {
                if (gl_locked && procs.unlock_objects)
                    procs.unlock_objects(interop_device, 1, &interop_obj);
                procs.unregister_object(interop_device, interop_obj);
            }
            interop_obj = nullptr;
        }
        gl_locked = false;
        params_configured = false;
    }

    void detach_gl_context(HGLRC current_ctx)
    {
        unregister_internal(current_ctx);
        if (owns_gl_tex && gl_tex_id != 0 && current_ctx == gl_ctx)
        {
            glDeleteTextures(1, &gl_tex_id);
        }
        if (owns_gl_tex)
        {
            gl_tex_id = 0;
            owns_gl_tex = false;
        }
        if (gl_ctx)
        {
            release_gl_context_interop(gl_ctx, current_ctx);
            gl_ctx = nullptr;
            interop_device = nullptr;
            procs = {};
        }
    }

    bool ensure_gl_interop(HGLRC current_ctx)
    {
        if (!current_ctx)
            return false;

        if (gl_ctx == current_ctx && interop_device && procs.is_valid())
            return true;

        if (gl_ctx && gl_ctx != current_ctx)
            detach_gl_context(current_ctx);

        GlContextInterop entry;
        if (!acquire_gl_context_interop(current_ctx, entry))
            return false;

        gl_ctx = current_ctx;
        interop_device = entry.interop_device;
        procs = entry.procs;
        return true;
    }

    void promote_pending_if_any(HGLRC current_ctx)
    {
        if (!pending_dst_tex)
            return;

        unregister_internal(current_ctx);
        if (dst_tex)
            dst_tex->Release();

        dst_tex = pending_dst_tex;
        dst_w = pending_dst_w;
        dst_h = pending_dst_h;
        dst_format = pending_dst_format;

        pending_dst_tex = nullptr;
        pending_dst_w = 0;
        pending_dst_h = 0;
        pending_dst_format = DXGI_FORMAT_UNKNOWN;
    }

    bool register_dst_with_gl(HGLRC current_ctx)
    {
        if (!dst_tex || !current_ctx)
            return false;
        if (!ensure_gl_interop(current_ctx))
            return false;
        if (interop_obj)
            return true;

        if (gl_tex_id == 0)
        {
            glGenTextures(1, &gl_tex_id);
            owns_gl_tex = true;
        }

        interop_obj = procs.register_object(
            interop_device,
            dst_tex,
            gl_tex_id,
            GL_TEXTURE_2D,
            WGL_ACCESS_READ_ONLY_NV);

        if (!interop_obj)
        {
            log_error_once_in_a_while("wglDXRegisterObjectNV failed for persistent destination texture.");
            return false;
        }

        gl_locked = false;
        params_configured = false;
        return true;
    }

    bool lock_internal(HGLRC current_ctx)
    {
        if (!current_ctx)
            return false;

        promote_pending_if_any(current_ctx);

        if (!dst_tex)
            return false;

        if (!interop_obj)
        {
            if (!register_dst_with_gl(current_ctx))
                return false;
        }

        if (gl_locked)
            return true;

        if (current_ctx != gl_ctx || !interop_device || !procs.lock_objects)
            return false;

        if (!procs.lock_objects(interop_device, 1, &interop_obj))
        {
            log_error_once_in_a_while("wglDXLockObjectsNV failed.");
            return false;
        }

        gl_locked = true;
        if (!params_configured && gl_tex_id != 0)
        {
            configure_gl_texture_params(gl_tex_id);
            params_configured = true;
        }
        return true;
    }

    bool copy_frame(const GpuPaintFrameInfo &info)
    {
        if (!info.handle_id)
            return false;

        ID3D11Device *device = nullptr;
        ID3D11Device1 *device1 = nullptr;
        ID3D11DeviceContext *context = nullptr;
        {
            std::lock_guard<std::mutex> lock(g_shared.mutex);
            if (!ensure_d3d11_locked())
                return false;
            device = g_shared.device;
            device1 = g_shared.device1;
            context = g_shared.context;
        }

        HANDLE shared_handle = reinterpret_cast<HANDLE>(static_cast<uintptr_t>(info.handle_id));
        ID3D11Texture2D *src_tex = nullptr;
        HRESULT hr = E_FAIL;

        // CEF 124+/151 delivers NT handles from a rotating pool. Always reopen
        // the handle on each callback and never cache or CloseHandle() it.
        if (device1)
        {
            hr = device1->OpenSharedResource1(
                shared_handle, __uuidof(ID3D11Texture2D), reinterpret_cast<void **>(&src_tex));
        }
        if ((FAILED(hr) || !src_tex) && (!device1 || hr == E_INVALIDARG))
        {
            hr = device->OpenSharedResource(
                shared_handle, __uuidof(ID3D11Texture2D), reinterpret_cast<void **>(&src_tex));
        }
        if (FAILED(hr) || !src_tex)
        {
            log_error_once_in_a_while("Failed to open CEF shared D3D11 texture handle.", hr);
            return false;
        }

        D3D11_TEXTURE2D_DESC src_desc = {};
        src_tex->GetDesc(&src_desc);

        const int src_w = static_cast<int>(src_desc.Width);
        const int src_h = static_cast<int>(src_desc.Height);
        if (src_w <= 0 || src_h <= 0)
        {
            src_tex->Release();
            return false;
        }

        // Respect content_rect when CEF allocates padded coded_size buffers.
        int box_x = 0;
        int box_y = 0;
        int copy_w = src_w;
        int copy_h = src_h;
        if (info.content_w > 0 && info.content_h > 0)
        {
            box_x = std::max(0, std::min(info.content_x, src_w));
            box_y = std::max(0, std::min(info.content_y, src_h));
            copy_w = std::max(0, std::min(info.content_w, src_w - box_x));
            copy_h = std::max(0, std::min(info.content_h, src_h - box_y));
            if (copy_w <= 0 || copy_h <= 0)
            {
                box_x = 0;
                box_y = 0;
                copy_w = src_w;
                copy_h = src_h;
            }
        }

        const bool full_copy = (box_x == 0 && box_y == 0 && copy_w == src_w && copy_h == src_h);
        const DXGI_FORMAT target_fmt = normalize_dst_format(src_desc.Format, info.format);

        const HGLRC current_ctx = wglGetCurrentContext();
        const bool on_gl_context = (current_ctx != nullptr && (gl_ctx == nullptr || current_ctx == gl_ctx));

        // If the destination is currently locked by OpenGL on another context/thread
        // we cannot write into it right now without violating WGL_NV_DX_interop.
        if (gl_locked && !on_gl_context)
        {
            src_tex->Release();
            return false;
        }

        bool copied = false;
        bool need_reregister = false;

        // Determine active destination dimensions/texture.
        ID3D11Texture2D *active_dst = pending_dst_tex ? pending_dst_tex : dst_tex;
        int active_w = pending_dst_tex ? pending_dst_w : dst_w;
        int active_h = pending_dst_tex ? pending_dst_h : dst_h;
        DXGI_FORMAT active_fmt = pending_dst_tex ? pending_dst_format : dst_format;

        const bool size_or_fmt_changed =
            (!active_dst || active_w != copy_w || active_h != copy_h || active_fmt != target_fmt);

        if (size_or_fmt_changed)
        {
            if (interop_obj && !on_gl_context)
            {
                // Cannot call wglDXUnregisterObjectNV without the owning GL context.
                // Stage the new persistent texture until lock_for_gl() runs on gl_ctx.
                if (pending_dst_tex)
                    pending_dst_tex->Release();
                pending_dst_tex = create_persistent_texture(copy_w, copy_h, target_fmt);
                if (!pending_dst_tex)
                {
                    pending_dst_w = 0;
                    pending_dst_h = 0;
                    pending_dst_format = DXGI_FORMAT_UNKNOWN;
                    src_tex->Release();
                    return false;
                }
                pending_dst_w = copy_w;
                pending_dst_h = copy_h;
                pending_dst_format = target_fmt;
                active_dst = pending_dst_tex;
            }
            else
            {
                // Same GL context (or no interop object registered yet): recreate
                // dst_tex and re-register it to the SAME persistent gl_tex_id.
                if (interop_obj)
                {
                    unregister_internal(current_ctx);
                }
                if (pending_dst_tex)
                {
                    pending_dst_tex->Release();
                    pending_dst_tex = nullptr;
                    pending_dst_w = 0;
                    pending_dst_h = 0;
                    pending_dst_format = DXGI_FORMAT_UNKNOWN;
                }
                if (dst_tex)
                {
                    dst_tex->Release();
                    dst_tex = nullptr;
                }
                dst_tex = create_persistent_texture(copy_w, copy_h, target_fmt);
                if (!dst_tex)
                {
                    dst_w = 0;
                    dst_h = 0;
                    dst_format = DXGI_FORMAT_UNKNOWN;
                    src_tex->Release();
                    return false;
                }
                dst_w = copy_w;
                dst_h = copy_h;
                dst_format = target_fmt;
                active_dst = dst_tex;
                need_reregister = true;
            }
        }
        else if (active_dst == dst_tex && gl_locked)
        {
            // Normal hot path (99.9% of frames): unlock persistent destination
            // texture for D3D11 write — NO wglDXRegisterObjectNV / Unregister!
            if (!unlock_internal(current_ctx))
            {
                src_tex->Release();
                return false;
            }
        }

        // Pure VRAM GPU-to-GPU copy into pybindcef's persistent destination texture.
        if (full_copy)
        {
            context->CopyResource(active_dst, src_tex);
        }
        else
        {
            D3D11_BOX src_box = {};
            src_box.left = static_cast<UINT>(box_x);
            src_box.top = static_cast<UINT>(box_y);
            src_box.front = 0;
            src_box.right = static_cast<UINT>(box_x + copy_w);
            src_box.bottom = static_cast<UINT>(box_y + copy_h);
            src_box.back = 1;
            context->CopySubresourceRegion(active_dst, 0, 0, 0, 0, src_tex, 0, &src_box);
        }

        // Submit the GPU copy immediately before returning so Chromium can safely
        // recycle the source texture and OpenGL sees the completed frame.
        context->Flush();
        copied = true;

        // Immediately release our COM wrapper over CEF's shared texture.
        src_tex->Release();

        // If a GL context is active on this thread, keep the persistent OpenGL
        // texture registered and locked so frameworks like Kivy can sample it
        // directly without calling lock/unlock around every draw.
        if (on_gl_context)
        {
            if (need_reregister || !interop_obj)
            {
                if (register_dst_with_gl(current_ctx))
                {
                    lock_internal(current_ctx);
                }
            }
            else
            {
                lock_internal(current_ctx);
            }
        }

        return copied;
    }
};

GpuTextureBridge::GpuTextureBridge() : impl_(new Impl()) {}

GpuTextureBridge::~GpuTextureBridge()
{
    release();
    delete impl_;
}

bool GpuTextureBridge::bind_gl_texture(uint32_t tex_id)
{
    const HGLRC current_ctx = wglGetCurrentContext();
    const GLuint target_id = static_cast<GLuint>(tex_id);

    if (impl_->gl_tex_id == target_id && impl_->interop_obj)
        return true;

    if (impl_->interop_obj)
    {
        if (current_ctx != impl_->gl_ctx)
            return false;
        impl_->unregister_internal(current_ctx);
    }

    if (impl_->owns_gl_tex && impl_->gl_tex_id != 0 && current_ctx == impl_->gl_ctx)
    {
        glDeleteTextures(1, &impl_->gl_tex_id);
    }

    impl_->gl_tex_id = target_id;
    impl_->owns_gl_tex = false;
    impl_->params_configured = false;

    if (!current_ctx)
        return false;

    if (!impl_->ensure_gl_interop(current_ctx))
        return false;

    if (impl_->dst_tex || impl_->pending_dst_tex)
    {
        return impl_->lock_internal(current_ctx);
    }

    return true;
}

bool GpuTextureBridge::copy_accelerated_frame(const GpuPaintFrameInfo &info)
{
    return impl_->copy_frame(info);
}

bool GpuTextureBridge::lock_for_gl()
{
    return impl_->lock_internal(wglGetCurrentContext());
}

bool GpuTextureBridge::unlock_for_gl()
{
    return impl_->unlock_internal(wglGetCurrentContext());
}

void GpuTextureBridge::release()
{
    if (!impl_)
        return;

    const HGLRC current_ctx = wglGetCurrentContext();
    impl_->detach_gl_context(current_ctx);

    if (impl_->pending_dst_tex)
    {
        impl_->pending_dst_tex->Release();
        impl_->pending_dst_tex = nullptr;
    }
    impl_->pending_dst_w = 0;
    impl_->pending_dst_h = 0;
    impl_->pending_dst_format = DXGI_FORMAT_UNKNOWN;

    if (impl_->dst_tex)
    {
        impl_->dst_tex->Release();
        impl_->dst_tex = nullptr;
    }
    impl_->dst_w = 0;
    impl_->dst_h = 0;
    impl_->dst_format = DXGI_FORMAT_UNKNOWN;
}

uint32_t GpuTextureBridge::gl_texture_id() const
{
    return static_cast<uint32_t>(impl_->gl_tex_id);
}

int GpuTextureBridge::width() const
{
    return impl_->pending_dst_tex ? impl_->pending_dst_w : impl_->dst_w;
}

int GpuTextureBridge::height() const
{
    return impl_->pending_dst_tex ? impl_->pending_dst_h : impl_->dst_h;
}

bool init_graphics_bridge()
{
    std::lock_guard<std::mutex> lock(g_shared.mutex);
    return ensure_d3d11_locked();
}

bool is_gpu_interop_supported()
{
    const HGLRC current_ctx = wglGetCurrentContext();
    if (!current_ctx)
        return false;

    GlContextInterop entry;
    if (!acquire_gl_context_interop(current_ctx, entry))
        return false;

    release_gl_context_interop(current_ctx, current_ctx);
    return true;
}
