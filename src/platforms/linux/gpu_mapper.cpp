#include "common/gpu_mapper.h"

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <stdint.h>

#include <algorithm>
#include <climits>
#include <cstring>
#include <iostream>
#include <mutex>
#include <string>

//
// Self-contained EGL / GL / DRM definitions so Linux builds succeed even when
// libegl-dev / libgles-dev / libdrm-dev headers are not installed.
//
namespace
{
using EGLDisplay = void *;
using EGLContext = void *;
using EGLClientBuffer = void *;
using EGLImageKHR = void *;
using EGLint = int32_t;
using EGLenum = unsigned int;
using EGLBoolean = unsigned int;

using GLuint = unsigned int;
using GLint = int;
using GLenum = unsigned int;
using GLsizei = int;
using GLubyte = unsigned char;
using GLeglImageOES = void *;

constexpr EGLDisplay kEglNoDisplay = nullptr;
constexpr EGLContext kEglNoContext = nullptr;
constexpr EGLImageKHR kEglNoImageKhr = nullptr;

constexpr EGLint kEglNone = 0x3038;
constexpr EGLint kEglExtensions = 0x3055;
constexpr EGLint kEglHeight = 0x3056;
constexpr EGLint kEglWidth = 0x3057;
constexpr EGLenum kEglLinuxDmaBufExt = 0x3270;
constexpr EGLint kEglLinuxDrmFourccExt = 0x3271;

constexpr EGLint kDmaBufPlaneFdAttrs[kMaxDmaBufPlanes] = {0x3272, 0x3275, 0x3278, 0x3440};
constexpr EGLint kDmaBufPlaneOffsetAttrs[kMaxDmaBufPlanes] = {0x3273, 0x3276, 0x3279, 0x3441};
constexpr EGLint kDmaBufPlanePitchAttrs[kMaxDmaBufPlanes] = {0x3274, 0x3277, 0x327A, 0x3442};
constexpr EGLint kDmaBufPlaneModLoAttrs[kMaxDmaBufPlanes] = {0x3443, 0x3445, 0x3447, 0x3449};
constexpr EGLint kDmaBufPlaneModHiAttrs[kMaxDmaBufPlanes] = {0x3444, 0x3446, 0x3448, 0x344A};

// Little-endian DRM fourcc values from <drm_fourcc.h>
constexpr uint32_t kDrmFormatArgb8888 = 0x34325241u; // 'AR24' -> bytes [B, G, R, A] (BGRA_8888)
constexpr uint32_t kDrmFormatAbgr8888 = 0x34324241u; // 'AB24' -> bytes [R, G, B, A] (RGBA_8888)

// Matches cef_color_type_t in include/internal/cef_types_color.h
constexpr int kCefColorTypeRgba8888 = 0;

constexpr GLenum kGlTexture2d = 0x0DE1;
constexpr GLenum kGlRgba = 0x1908;
constexpr GLenum kGlUnsignedByte = 0x1401;
constexpr GLenum kGlVersion = 0x1F02;
constexpr GLenum kGlLinear = 0x2601;
constexpr GLenum kGlClampToEdge = 0x812F;
constexpr GLenum kGlTextureMagFilter = 0x2800;
constexpr GLenum kGlTextureMinFilter = 0x2801;
constexpr GLenum kGlTextureWrapS = 0x2802;
constexpr GLenum kGlTextureWrapT = 0x2803;
constexpr GLenum kGlTextureBinding2d = 0x8069;
constexpr GLenum kGlFramebuffer = 0x8D40;
constexpr GLenum kGlReadFramebuffer = 0x8CA8;
constexpr GLenum kGlDrawFramebuffer = 0x8CA9;
constexpr GLenum kGlFramebufferBinding = 0x8CA6;
constexpr GLenum kGlReadFramebufferBinding = 0x8CAA;
constexpr GLenum kGlColorAttachment0 = 0x8CE0;
constexpr GLenum kGlFramebufferComplete = 0x8CD5;

using PfnEglGetCurrentDisplay = EGLDisplay (*)();
using PfnEglGetCurrentContext = EGLContext (*)();
using PfnEglQueryString = const char *(*)(EGLDisplay, EGLint);
using PfnEglGetError = EGLint (*)();
using PfnEglGetProcAddress = void *(*)(const char *);
using PfnEglCreateImageKhr = EGLImageKHR (*)(EGLDisplay, EGLContext, EGLenum, EGLClientBuffer, const EGLint *);
using PfnEglDestroyImageKhr = EGLBoolean (*)(EGLDisplay, EGLImageKHR);
using PfnGlEglImageTargetTexture2dOes = void (*)(GLenum, GLeglImageOES);

using PfnGlGenTextures = void (*)(GLsizei, GLuint *);
using PfnGlDeleteTextures = void (*)(GLsizei, const GLuint *);
using PfnGlBindTexture = void (*)(GLenum, GLuint);
using PfnGlTexImage2d = void (*)(GLenum, GLint, GLint, GLsizei, GLsizei, GLint, GLenum, GLenum, const void *);
using PfnGlTexParameteri = void (*)(GLenum, GLenum, GLint);
using PfnGlCopyTexSubImage2d = void (*)(GLenum, GLint, GLint, GLint, GLint, GLint, GLsizei, GLsizei);
using PfnGlGetIntegerv = void (*)(GLenum, GLint *);
using PfnGlGetString = const GLubyte *(*)(GLenum);
using PfnGlFlush = void (*)();
using PfnGlGenFramebuffers = void (*)(GLsizei, GLuint *);
using PfnGlDeleteFramebuffers = void (*)(GLsizei, const GLuint *);
using PfnGlBindFramebuffer = void (*)(GLenum, GLuint);
using PfnGlFramebufferTexture2d = void (*)(GLenum, GLenum, GLenum, GLuint, GLint);
using PfnGlCheckFramebufferStatus = GLenum (*)(GLenum);

struct EglGlApi
{
    std::mutex mutex;
    bool initialized = false;
    bool loaded_ok = false;
    bool warned_no_egl_ctx = false;

    void *egl_lib = nullptr;
    void *gl_lib = nullptr;

    PfnEglGetCurrentDisplay eglGetCurrentDisplay = nullptr;
    PfnEglGetCurrentContext eglGetCurrentContext = nullptr;
    PfnEglQueryString eglQueryString = nullptr;
    PfnEglGetError eglGetError = nullptr;
    PfnEglGetProcAddress eglGetProcAddress = nullptr;
    PfnEglCreateImageKhr eglCreateImageKHR = nullptr;
    PfnEglDestroyImageKhr eglDestroyImageKHR = nullptr;
    PfnGlEglImageTargetTexture2dOes glEGLImageTargetTexture2DOES = nullptr;

    PfnGlGenTextures glGenTextures = nullptr;
    PfnGlDeleteTextures glDeleteTextures = nullptr;
    PfnGlBindTexture glBindTexture = nullptr;
    PfnGlTexImage2d glTexImage2D = nullptr;
    PfnGlTexParameteri glTexParameteri = nullptr;
    PfnGlCopyTexSubImage2d glCopyTexSubImage2D = nullptr;
    PfnGlGetIntegerv glGetIntegerv = nullptr;
    PfnGlGetString glGetString = nullptr;
    PfnGlFlush glFlush = nullptr;
    PfnGlGenFramebuffers glGenFramebuffers = nullptr;
    PfnGlDeleteFramebuffers glDeleteFramebuffers = nullptr;
    PfnGlBindFramebuffer glBindFramebuffer = nullptr;
    PfnGlFramebufferTexture2d glFramebufferTexture2D = nullptr;
    PfnGlCheckFramebufferStatus glCheckFramebufferStatus = nullptr;

    template <typename T>
    T load_gl_sym(const char *name)
    {
        // Prefer RTLD_DEFAULT so we always target the GL/GLES library already
        // loaded by the host toolkit (Kivy, Qt, SDL2, etc.).
        if (void *sym = dlsym(RTLD_DEFAULT, name))
            return reinterpret_cast<T>(sym);
        if (eglGetProcAddress)
        {
            if (void *sym = eglGetProcAddress(name))
                return reinterpret_cast<T>(sym);
        }
        if (gl_lib)
        {
            if (void *sym = dlsym(gl_lib, name))
                return reinterpret_cast<T>(sym);
        }
        return nullptr;
    }

    template <typename T>
    T load_egl_ext(const char *name)
    {
        if (eglGetProcAddress)
        {
            if (void *sym = eglGetProcAddress(name))
                return reinterpret_cast<T>(sym);
        }
        if (egl_lib)
        {
            if (void *sym = dlsym(egl_lib, name))
                return reinterpret_cast<T>(sym);
        }
        return nullptr;
    }

    bool ensure_loaded()
    {
        std::lock_guard<std::mutex> lock(mutex);
        if (initialized)
            return loaded_ok;
        initialized = true;

        egl_lib = dlopen("libEGL.so.1", RTLD_LAZY | RTLD_LOCAL);
        if (!egl_lib)
            egl_lib = dlopen("libEGL.so", RTLD_LAZY | RTLD_LOCAL);
        if (!egl_lib)
        {
            std::cout << "[GPU Bridge] libEGL not found; DMA-BUF interop unavailable." << std::endl;
            return false;
        }

        gl_lib = dlopen("libGLESv2.so.2", RTLD_LAZY | RTLD_LOCAL);
        if (!gl_lib)
            gl_lib = dlopen("libGL.so.1", RTLD_LAZY | RTLD_LOCAL);
        if (!gl_lib)
            gl_lib = dlopen("libGL.so", RTLD_LAZY | RTLD_LOCAL);

        eglGetCurrentDisplay = reinterpret_cast<PfnEglGetCurrentDisplay>(dlsym(egl_lib, "eglGetCurrentDisplay"));
        eglGetCurrentContext = reinterpret_cast<PfnEglGetCurrentContext>(dlsym(egl_lib, "eglGetCurrentContext"));
        eglQueryString = reinterpret_cast<PfnEglQueryString>(dlsym(egl_lib, "eglQueryString"));
        eglGetError = reinterpret_cast<PfnEglGetError>(dlsym(egl_lib, "eglGetError"));
        eglGetProcAddress = reinterpret_cast<PfnEglGetProcAddress>(dlsym(egl_lib, "eglGetProcAddress"));

        if (!eglGetCurrentDisplay || !eglGetCurrentContext || !eglQueryString || !eglGetError || !eglGetProcAddress)
        {
            std::cout << "[GPU Bridge] Missing core EGL symbols; DMA-BUF interop unavailable." << std::endl;
            return false;
        }

        eglCreateImageKHR = load_egl_ext<PfnEglCreateImageKhr>("eglCreateImageKHR");
        eglDestroyImageKHR = load_egl_ext<PfnEglDestroyImageKhr>("eglDestroyImageKHR");
        glEGLImageTargetTexture2DOES = load_egl_ext<PfnGlEglImageTargetTexture2dOes>("glEGLImageTargetTexture2DOES");

        glGenTextures = load_gl_sym<PfnGlGenTextures>("glGenTextures");
        glDeleteTextures = load_gl_sym<PfnGlDeleteTextures>("glDeleteTextures");
        glBindTexture = load_gl_sym<PfnGlBindTexture>("glBindTexture");
        glTexImage2D = load_gl_sym<PfnGlTexImage2d>("glTexImage2D");
        glTexParameteri = load_gl_sym<PfnGlTexParameteri>("glTexParameteri");
        glCopyTexSubImage2D = load_gl_sym<PfnGlCopyTexSubImage2d>("glCopyTexSubImage2D");
        glGetIntegerv = load_gl_sym<PfnGlGetIntegerv>("glGetIntegerv");
        glGetString = load_gl_sym<PfnGlGetString>("glGetString");
        glFlush = load_gl_sym<PfnGlFlush>("glFlush");
        glGenFramebuffers = load_gl_sym<PfnGlGenFramebuffers>("glGenFramebuffers");
        glDeleteFramebuffers = load_gl_sym<PfnGlDeleteFramebuffers>("glDeleteFramebuffers");
        glBindFramebuffer = load_gl_sym<PfnGlBindFramebuffer>("glBindFramebuffer");
        glFramebufferTexture2D = load_gl_sym<PfnGlFramebufferTexture2d>("glFramebufferTexture2D");
        glCheckFramebufferStatus = load_gl_sym<PfnGlCheckFramebufferStatus>("glCheckFramebufferStatus");

        loaded_ok = eglCreateImageKHR && eglDestroyImageKHR && glEGLImageTargetTexture2DOES &&
                    glGenTextures && glDeleteTextures && glBindTexture && glTexImage2D &&
                    glTexParameteri && glCopyTexSubImage2D && glGetIntegerv && glFlush &&
                    glGenFramebuffers && glDeleteFramebuffers && glBindFramebuffer &&
                    glFramebufferTexture2D && glCheckFramebufferStatus;

        if (!loaded_ok)
        {
            std::cout << "[GPU Bridge] Missing required EGL/GL extension functions for DMA-BUF interop." << std::endl;
        }
        return loaded_ok;
    }
};

EglGlApi g_api;

bool has_extension_token(const char *extensions, const char *token)
{
    if (!extensions || !token)
        return false;
    const size_t len = std::strlen(token);
    const char *p = extensions;
    while ((p = std::strstr(p, token)) != nullptr)
    {
        const bool start_ok = (p == extensions) || (p[-1] == ' ');
        const char end = p[len];
        const bool end_ok = (end == '\0') || (end == ' ');
        if (start_ok && end_ok)
            return true;
        p += len;
    }
    return false;
}

bool check_egl_dmabuf_support(EGLDisplay &out_dpy, EGLContext &out_ctx, bool &out_has_modifiers)
{
    out_dpy = kEglNoDisplay;
    out_ctx = kEglNoContext;
    out_has_modifiers = false;

    if (!g_api.ensure_loaded())
        return false;

    EGLDisplay dpy = g_api.eglGetCurrentDisplay();
    EGLContext ctx = g_api.eglGetCurrentContext();
    if (dpy == kEglNoDisplay || ctx == kEglNoContext)
    {
        if (!g_api.warned_no_egl_ctx)
        {
            g_api.warned_no_egl_ctx = true;
            std::cout << "[GPU Bridge] No active EGL context (likely running GLX on X11). "
                         "Use EGL (e.g. SDL_VIDEODRIVER=wayland or SDL_VIDEO_X11_FORCE_EGL=1) "
                         "for Linux DMA-BUF acceleration; falling back to CPU paint."
                      << std::endl;
        }
        return false;
    }

    const char *exts = g_api.eglQueryString(dpy, kEglExtensions);
    if (!exts)
        return false;

    const bool has_image = has_extension_token(exts, "EGL_KHR_image_base") ||
                           has_extension_token(exts, "EGL_KHR_image");
    const bool has_dmabuf = has_extension_token(exts, "EGL_EXT_image_dma_buf_import");
    if (!has_image || !has_dmabuf)
    {
        std::cout << "[GPU Bridge] Current EGL display lacks EGL_KHR_image_base / EGL_EXT_image_dma_buf_import."
                  << std::endl;
        return false;
    }

    out_dpy = dpy;
    out_ctx = ctx;
    out_has_modifiers = has_extension_token(exts, "EGL_EXT_image_dma_buf_import_modifiers");
    return true;
}

bool is_gles2_context()
{
    if (!g_api.glGetString)
        return false;
    const char *ver = reinterpret_cast<const char *>(g_api.glGetString(kGlVersion));
    return ver && std::strncmp(ver, "OpenGL ES 2.", 12) == 0;
}

void configure_gl_texture_params(GLuint tex_id)
{
    GLint prev_tex = 0;
    g_api.glGetIntegerv(kGlTextureBinding2d, &prev_tex);
    g_api.glBindTexture(kGlTexture2d, tex_id);
    g_api.glTexParameteri(kGlTexture2d, kGlTextureMinFilter, static_cast<GLint>(kGlLinear));
    g_api.glTexParameteri(kGlTexture2d, kGlTextureMagFilter, static_cast<GLint>(kGlLinear));
    g_api.glTexParameteri(kGlTexture2d, kGlTextureWrapS, static_cast<GLint>(kGlClampToEdge));
    g_api.glTexParameteri(kGlTexture2d, kGlTextureWrapT, static_cast<GLint>(kGlClampToEdge));
    g_api.glBindTexture(kGlTexture2d, static_cast<GLuint>(prev_tex));
}

EGLImageKHR create_dmabuf_egl_image(EGLDisplay dpy,
                                    const GpuPaintFrameInfo &info,
                                    int coded_w,
                                    int coded_h,
                                    uint32_t drm_fourcc,
                                    bool with_modifiers)
{
    const int plane_count = std::min(info.plane_count, kMaxDmaBufPlanes);
    if (plane_count <= 0)
        return kEglNoImageKhr;

    // Max attributes: 6 header + 10 per plane (fd, offset, pitch, mod_lo, mod_hi) + EGL_NONE
    EGLint attribs[6 + kMaxDmaBufPlanes * 10 + 1];
    int idx = 0;
    attribs[idx++] = kEglWidth;
    attribs[idx++] = static_cast<EGLint>(coded_w);
    attribs[idx++] = kEglHeight;
    attribs[idx++] = static_cast<EGLint>(coded_h);
    attribs[idx++] = kEglLinuxDrmFourccExt;
    attribs[idx++] = static_cast<EGLint>(drm_fourcc);

    const EGLint mod_lo = static_cast<EGLint>(info.modifier & 0xffffffffULL);
    const EGLint mod_hi = static_cast<EGLint>((info.modifier >> 32) & 0xffffffffULL);

    for (int i = 0; i < plane_count; ++i)
    {
        const DmaBufPlane &plane = info.planes[i];
        if (plane.fd < 0 || plane.stride == 0)
            return kEglNoImageKhr;
        if (plane.offset > static_cast<uint64_t>(INT_MAX))
            return kEglNoImageKhr;

        attribs[idx++] = kDmaBufPlaneFdAttrs[i];
        attribs[idx++] = static_cast<EGLint>(plane.fd);
        attribs[idx++] = kDmaBufPlaneOffsetAttrs[i];
        attribs[idx++] = static_cast<EGLint>(plane.offset);
        attribs[idx++] = kDmaBufPlanePitchAttrs[i];
        attribs[idx++] = static_cast<EGLint>(plane.stride);

        if (with_modifiers)
        {
            attribs[idx++] = kDmaBufPlaneModLoAttrs[i];
            attribs[idx++] = mod_lo;
            attribs[idx++] = kDmaBufPlaneModHiAttrs[i];
            attribs[idx++] = mod_hi;
        }
    }

    attribs[idx++] = kEglNone;

    // EGL_EXT_image_dma_buf_import requires EGL_NO_CONTEXT.
    // Ownership of plane fds remains with CEF (do NOT close them here).
    return g_api.eglCreateImageKHR(dpy, kEglNoContext, kEglLinuxDmaBufExt, nullptr, attribs);
}

} // namespace

struct GpuTextureBridge::Impl
{
    // Single persistent OpenGL destination texture — ID never changes across
    // frames or resizes.
    GLuint gl_tex_id = 0;
    bool owns_gl_tex = false;
    int dst_w = 0;
    int dst_h = 0;
    bool params_configured = false;

    // Scratch import texture & FBO used only synchronously inside
    // OnAcceleratedPaint to copy the imported DMA-BUF into gl_tex_id in VRAM.
    GLuint src_gl_tex = 0;
    GLuint src_fbo = 0;

    EGLDisplay egl_dpy = kEglNoDisplay;
    EGLContext egl_ctx = kEglNoContext;
    bool has_dmabuf_modifiers = false;
    bool checked_gles2 = false;
    bool gles2 = false;

    uint32_t error_logs = 0;

    void log_error_once_in_a_while(const char *msg, EGLint err = 0)
    {
        if (error_logs < 5)
        {
            std::cout << "[GPU Bridge] " << msg;
            if (err != 0)
                std::cout << " EGL error: 0x" << std::hex << err << std::dec;
            std::cout << std::endl;
            error_logs++;
        }
    }

    void detach_gl_resources(EGLContext current_ctx)
    {
        const bool can_call_gl = (current_ctx != kEglNoContext && current_ctx == egl_ctx && g_api.loaded_ok);
        if (can_call_gl)
        {
            if (src_fbo != 0)
            {
                g_api.glDeleteFramebuffers(1, &src_fbo);
            }
            if (src_gl_tex != 0)
            {
                g_api.glDeleteTextures(1, &src_gl_tex);
            }
            if (owns_gl_tex && gl_tex_id != 0)
            {
                g_api.glDeleteTextures(1, &gl_tex_id);
            }
        }

        src_fbo = 0;
        src_gl_tex = 0;
        if (owns_gl_tex)
        {
            gl_tex_id = 0;
            owns_gl_tex = false;
        }
        dst_w = 0;
        dst_h = 0;
        params_configured = false;
        egl_dpy = kEglNoDisplay;
        egl_ctx = kEglNoContext;
        has_dmabuf_modifiers = false;
        checked_gles2 = false;
        gles2 = false;
    }

    bool ensure_context(EGLDisplay &dpy, EGLContext &ctx)
    {
        if (!check_egl_dmabuf_support(dpy, ctx, has_dmabuf_modifiers))
            return false;

        if (egl_ctx != kEglNoContext && (egl_ctx != ctx || egl_dpy != dpy))
        {
            detach_gl_resources(ctx);
        }

        egl_dpy = dpy;
        egl_ctx = ctx;

        if (!checked_gles2)
        {
            gles2 = is_gles2_context();
            checked_gles2 = true;
        }
        return true;
    }

    bool copy_frame(const GpuPaintFrameInfo &info)
    {
        if (info.plane_count <= 0)
            return false;

        EGLDisplay dpy = kEglNoDisplay;
        EGLContext ctx = kEglNoContext;
        if (!ensure_context(dpy, ctx))
            return false;

        // Determine the full coded dimensions of the incoming DMA-BUF.
        int coded_w = info.coded_w > 0 ? info.coded_w : (info.content_w > 0 ? info.content_w : info.view_w);
        int coded_h = info.coded_h > 0 ? info.coded_h : (info.content_h > 0 ? info.content_h : info.view_h);
        if (coded_w <= 0 || coded_h <= 0)
            return false;

        // Respect content_rect when CEF delivers padded coded_size buffers.
        int box_x = 0;
        int box_y = 0;
        int copy_w = coded_w;
        int copy_h = coded_h;
        if (info.content_w > 0 && info.content_h > 0)
        {
            box_x = std::max(0, std::min(info.content_x, coded_w));
            box_y = std::max(0, std::min(info.content_y, coded_h));
            copy_w = std::max(0, std::min(info.content_w, coded_w - box_x));
            copy_h = std::max(0, std::min(info.content_h, coded_h - box_y));
            if (copy_w <= 0 || copy_h <= 0)
            {
                box_x = 0;
                box_y = 0;
                copy_w = coded_w;
                copy_h = coded_h;
            }
        }

        const uint32_t drm_fourcc = (info.format == kCefColorTypeRgba8888)
                                        ? kDrmFormatAbgr8888
                                        : kDrmFormatArgb8888;

        const bool use_modifiers = has_dmabuf_modifiers && info.modifier != kDrmFormatModInvalid;
        EGLImageKHR egl_image = create_dmabuf_egl_image(dpy, info, coded_w, coded_h, drm_fourcc, use_modifiers);
        if (egl_image == kEglNoImageKhr && use_modifiers)
        {
            // Retry without explicit modifiers if the driver rejects them.
            egl_image = create_dmabuf_egl_image(dpy, info, coded_w, coded_h, drm_fourcc, false);
        }
        if (egl_image == kEglNoImageKhr)
        {
            log_error_once_in_a_while("eglCreateImageKHR failed for DMA-BUF frame.", g_api.eglGetError());
            return false;
        }

        // Save host GL bindings so Kivy / Qt / SDL2 state stays untouched.
        GLint prev_tex = 0;
        GLint prev_draw_fbo = 0;
        GLint prev_read_fbo = 0;
        g_api.glGetIntegerv(kGlTextureBinding2d, &prev_tex);
        if (gles2)
        {
            g_api.glGetIntegerv(kGlFramebufferBinding, &prev_draw_fbo);
            prev_read_fbo = prev_draw_fbo;
        }
        else
        {
            g_api.glGetIntegerv(kGlFramebufferBinding, &prev_draw_fbo);
            g_api.glGetIntegerv(kGlReadFramebufferBinding, &prev_read_fbo);
        }

        // Lazily create scratch import texture, scratch FBO, and (if not
        // caller-bound) our single persistent destination texture.
        if (src_gl_tex == 0)
        {
            g_api.glGenTextures(1, &src_gl_tex);
            g_api.glBindTexture(kGlTexture2d, src_gl_tex);
            g_api.glTexParameteri(kGlTexture2d, kGlTextureMinFilter, static_cast<GLint>(kGlLinear));
            g_api.glTexParameteri(kGlTexture2d, kGlTextureMagFilter, static_cast<GLint>(kGlLinear));
            g_api.glTexParameteri(kGlTexture2d, kGlTextureWrapS, static_cast<GLint>(kGlClampToEdge));
            g_api.glTexParameteri(kGlTexture2d, kGlTextureWrapT, static_cast<GLint>(kGlClampToEdge));
        }
        if (src_fbo == 0)
        {
            g_api.glGenFramebuffers(1, &src_fbo);
        }
        if (gl_tex_id == 0)
        {
            g_api.glGenTextures(1, &gl_tex_id);
            owns_gl_tex = true;
            dst_w = 0;
            dst_h = 0;
            params_configured = false;
        }

        // Attach CEF's DMA-BUF EGLImage to the scratch texture and bind it to
        // our scratch FBO as the read source.
        g_api.glBindTexture(kGlTexture2d, src_gl_tex);
        g_api.glEGLImageTargetTexture2DOES(kGlTexture2d, egl_image);

        g_api.glBindFramebuffer(kGlFramebuffer, src_fbo);
        g_api.glFramebufferTexture2D(kGlFramebuffer, kGlColorAttachment0, kGlTexture2d, src_gl_tex, 0);

        bool copied = false;
        if (g_api.glCheckFramebufferStatus(kGlFramebuffer) == kGlFramebufferComplete)
        {
            g_api.glBindTexture(kGlTexture2d, gl_tex_id);
            if (dst_w != copy_w || dst_h != copy_h)
            {
                // Allocate VRAM storage on the same persistent GL texture ID
                // only when dimensions change (GL_RGBA works on both GL and GLES).
                g_api.glTexImage2D(kGlTexture2d, 0, static_cast<GLint>(kGlRgba),
                                   copy_w, copy_h, 0, kGlRgba, kGlUnsignedByte, nullptr);
                dst_w = copy_w;
                dst_h = copy_h;
                if (!params_configured)
                {
                    g_api.glTexParameteri(kGlTexture2d, kGlTextureMinFilter, static_cast<GLint>(kGlLinear));
                    g_api.glTexParameteri(kGlTexture2d, kGlTextureMagFilter, static_cast<GLint>(kGlLinear));
                    g_api.glTexParameteri(kGlTexture2d, kGlTextureWrapS, static_cast<GLint>(kGlClampToEdge));
                    g_api.glTexParameteri(kGlTexture2d, kGlTextureWrapT, static_cast<GLint>(kGlClampToEdge));
                    params_configured = true;
                }
            }

            // Pure VRAM GPU-to-GPU copy (handles RGBA/BGRA swizzling, content_rect
            // cropping, ignores scissor/viewport, works on GL 2+/3+/4+ and GLES 2+/3+).
            g_api.glCopyTexSubImage2D(kGlTexture2d, 0, 0, 0, box_x, box_y, copy_w, copy_h);
            copied = true;
        }
        else
        {
            log_error_once_in_a_while("Scratch FBO incomplete for imported DMA-BUF EGLImage.");
        }

        // Detach the transient DMA-BUF texture from our FBO and flush so the
        // driver submits the VRAM copy immediately before CEF recycles the fd.
        g_api.glFramebufferTexture2D(kGlFramebuffer, kGlColorAttachment0, kGlTexture2d, 0, 0);
        g_api.glFlush();

        // Restore host GL state.
        if (gles2)
        {
            g_api.glBindFramebuffer(kGlFramebuffer, static_cast<GLuint>(prev_draw_fbo));
        }
        else
        {
            g_api.glBindFramebuffer(kGlDrawFramebuffer, static_cast<GLuint>(prev_draw_fbo));
            g_api.glBindFramebuffer(kGlReadFramebuffer, static_cast<GLuint>(prev_read_fbo));
        }
        g_api.glBindTexture(kGlTexture2d, static_cast<GLuint>(prev_tex));

        // Drop our EGLImage handle immediately; the driver retains an internal
        // reference until the queued glCopyTexSubImage2D finishes.
        g_api.eglDestroyImageKHR(dpy, egl_image);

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
    EGLDisplay dpy = kEglNoDisplay;
    EGLContext ctx = kEglNoContext;
    if (!impl_->ensure_context(dpy, ctx))
        return false;

    const GLuint target_id = static_cast<GLuint>(tex_id);
    if (impl_->gl_tex_id == target_id && target_id != 0)
        return true;

    if (impl_->owns_gl_tex && impl_->gl_tex_id != 0)
    {
        g_api.glDeleteTextures(1, &impl_->gl_tex_id);
    }

    impl_->gl_tex_id = target_id;
    impl_->owns_gl_tex = false;
    impl_->dst_w = 0;
    impl_->dst_h = 0;
    impl_->params_configured = false;

    if (target_id != 0)
    {
        configure_gl_texture_params(target_id);
        impl_->params_configured = true;
    }
    return true;
}

bool GpuTextureBridge::copy_accelerated_frame(const GpuPaintFrameInfo &info)
{
    return impl_->copy_frame(info);
}

bool GpuTextureBridge::lock_for_gl()
{
    // On Linux DMA-BUF, copies land directly in the persistent GL texture on
    // the active EGL context, so no cross-API lock is required.
    return impl_->gl_tex_id != 0;
}

bool GpuTextureBridge::unlock_for_gl()
{
    return true;
}

void GpuTextureBridge::release()
{
    if (!impl_)
        return;

    EGLContext current_ctx = kEglNoContext;
    if (g_api.loaded_ok && g_api.eglGetCurrentContext)
    {
        current_ctx = g_api.eglGetCurrentContext();
    }
    impl_->detach_gl_resources(current_ctx);
}

uint32_t GpuTextureBridge::gl_texture_id() const
{
    return static_cast<uint32_t>(impl_->gl_tex_id);
}

int GpuTextureBridge::width() const
{
    return impl_->dst_w;
}

int GpuTextureBridge::height() const
{
    return impl_->dst_h;
}

bool init_graphics_bridge()
{
    return g_api.ensure_loaded();
}

bool is_gpu_interop_supported()
{
    EGLDisplay dpy = kEglNoDisplay;
    EGLContext ctx = kEglNoContext;
    bool has_modifiers = false;
    return check_egl_dmabuf_support(dpy, ctx, has_modifiers);
}
