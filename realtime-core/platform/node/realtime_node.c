#include <node_api.h>
#include <stdint.h>
#include <stdlib.h>
#include "realtime_core.h"

typedef struct {
    rt_engine *engine;
    uint32_t studies;
} Handle;

static void numbers(napi_env env, napi_callback_info info, size_t *count, napi_value *argv) {
    napi_get_cb_info(env, info, count, argv, NULL, NULL);
}

static Handle *read_handle(napi_env env, napi_value value) {
    Handle *handle = NULL;
    if (napi_get_value_external(env, value, (void **)&handle) != napi_ok || !handle || !handle->engine) {
        napi_throw_type_error(env, NULL, "Invalid or closed realtime engine");
        return NULL;
    }
    return handle;
}

static void release(napi_env env, void *data, void *hint) {
    (void)env; (void)hint;
    Handle *handle = data;
    rt_free(handle->engine);
    free(handle);
}

static napi_value create(napi_env env, napi_callback_info info) {
    size_t argc = 1;
    napi_value argv[1], output;
    bool intraday;
    numbers(env, info, &argc, argv);
    if (argc != 1 || napi_get_value_bool(env, argv[0], &intraday) != napi_ok) {
        napi_throw_type_error(env, NULL, "Expected an intraday boolean"); return NULL;
    }
    Handle *handle = calloc(1, sizeof(Handle));
    if (!handle) { napi_throw_error(env, NULL, "Engine allocation failed"); return NULL; }
    handle->engine = rt_new(intraday);
    if (napi_create_external(env, handle, release, NULL, &output) != napi_ok) {
        release(env, handle, NULL); return NULL;
    }
    return output;
}

static napi_value add(napi_env env, napi_callback_info info) {
    size_t argc = 7;
    napi_value argv[7], result;
    uint32_t config[5];
    double option;
    numbers(env, info, &argc, argv);
    if (argc != 7) { napi_throw_type_error(env, NULL, "Expected six operator arguments"); return NULL; }
    Handle *handle = read_handle(env, argv[0]);
    if (!handle) return NULL;
    for (size_t i = 0; i < 5; i++) {
        if (napi_get_value_uint32(env, argv[i + 1], &config[i]) != napi_ok) {
            napi_throw_type_error(env, NULL, "Invalid indicator parameter"); return NULL;
        }
    }
    if (napi_get_value_double(env, argv[6], &option) != napi_ok) {
        napi_throw_type_error(env, NULL, "Invalid indicator option"); return NULL;
    }
    int32_t slot = rt_add(handle->engine, config[0], config[1], config[2], config[3], config[4], option);
    if (slot >= 0) handle->studies++;
    napi_create_int32(env, slot, &result);
    return result;
}

static napi_value apply(napi_env env, napi_callback_info info) {
    size_t argc = 4, length = 0, offset = 0;
    napi_value argv[4], buffer, result;
    double *bar, *output;
    napi_typedarray_type type;
    bool closed;
    numbers(env, info, &argc, argv);
    if (argc != 4) { napi_throw_type_error(env, NULL, "Expected handle, OHLCV, close flag and typed output"); return NULL; }
    Handle *handle = read_handle(env, argv[0]);
    if (!handle) return NULL;
    if (napi_get_typedarray_info(env, argv[1], &type, &length, (void **)&bar, &buffer, &offset) != napi_ok
        || type != napi_float64_array || length != 6
        || napi_get_value_bool(env, argv[2], &closed) != napi_ok
        || napi_get_typedarray_info(env, argv[3], &type, &length, (void **)&output, &buffer, &offset) != napi_ok
        || type != napi_float64_array || length < handle->studies * 3) {
        napi_throw_type_error(env, NULL, "Invalid engine buffers"); return NULL;
    }
    int32_t status = rt_apply(handle->engine, bar[0], bar[1], bar[2], bar[3], bar[4], bar[5], closed);
    if (status == 0 && handle->studies) {
        const double *values = rt_values(handle->engine);
        for (size_t i = 0; i < handle->studies * 3; i++) output[i] = values[i];
    }
    napi_create_int32(env, status, &result);
    return result;
}

static napi_value destroy(napi_env env, napi_callback_info info) {
    size_t argc = 1;
    napi_value argv[1], result;
    numbers(env, info, &argc, argv);
    if (argc != 1) { napi_throw_type_error(env, NULL, "Expected an engine handle"); return NULL; }
    Handle *handle = read_handle(env, argv[0]);
    if (!handle) return NULL;
    rt_free(handle->engine);
    handle->engine = NULL;
    napi_get_undefined(env, &result);
    return result;
}

NAPI_MODULE_INIT() {
    const napi_property_descriptor methods[] = {
        {"create", NULL, create, NULL, NULL, NULL, napi_default, NULL},
        {"configure", NULL, add, NULL, NULL, NULL, napi_default, NULL},
        {"update", NULL, apply, NULL, NULL, NULL, napi_default, NULL},
        {"destroy", NULL, destroy, NULL, NULL, NULL, napi_default, NULL},
    };
    napi_define_properties(env, exports, sizeof(methods) / sizeof(methods[0]), methods);
    return exports;
}
