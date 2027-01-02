#pragma once
#include <string>

bool platform_initialize_cef(const std::string& sub_path, const std::string& res_path, const std::string& cache_path, bool disable_gpu = false);