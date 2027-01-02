#include "platform_utils.h"
#include "main_app.h"

bool platform_initialize_cef(const std::string &sub_path, const std::string &res_path, const std::string &cache_path, bool disable_gpu)
{
    int argc = 1;
    char *argv[] = {(char *)"pybindcef"};
    CefMainArgs args(argc, argv);

    CefSettings settings;
    settings.no_sandbox = true;
    settings.windowless_rendering_enabled = true;
    settings.external_message_pump = false;
    settings.multi_threaded_message_loop = false;

    // This doesn't work. https://github.com/chromiumembedded/cef/issues/3749
    // CefString(&settings.resources_dir_path).FromASCII(res_path.c_str());
    // std::string locales_p = res_path + "/locales";
    // CefString(&settings.locales_dir_path).FromASCII(locales_p.c_str());

    std::string cache_p = cache_path.empty() ? (res_path + "/web_cache") : cache_path;
    if (cache_path == ":memory:") {
        cache_p = "";
    }
    CefString(&settings.cache_path).FromASCII(cache_p.c_str());
    CefString(&settings.browser_subprocess_path).FromASCII(sub_path.c_str());

    std::string log_p = res_path + "/cef.log";
    CefString(&settings.log_file).FromASCII(log_p.c_str());

    CefRefPtr<PyCefApp> app(new PyCefApp(res_path, disable_gpu));

    return CefInitialize(args, settings, app, nullptr);
}