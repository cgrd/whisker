// SPDX-License-Identifier: MIT
// The part of transcribe.cpp's API that src/stt.cpp uses, for the deck-e2e build.
#pragma once
#include <cstddef>
#include <cstdint>

#define TRANSCRIBE_BACKEND_MASK_CPU 1u
#define TRANSCRIBE_BACKEND_MASK_VULKAN 2u
#define TRANSCRIBE_BACKEND_MASK_ALL 0xFFFFFFFFu

struct transcribe_model;
struct transcribe_session;
struct transcribe_backend_init_params { uint32_t allowed_backends; };
struct transcribe_model_load_params { int unused; };
struct transcribe_session_params { int unused; };
struct transcribe_run_params { int unused; };
struct transcribe_stream_params { int unused; };
struct transcribe_stream_update { int unused; };
struct transcribe_stream_text { const char* full_text; };

void transcribe_backend_init_params_init(transcribe_backend_init_params*);
int transcribe_init_backends_ex(const transcribe_backend_init_params*);
void transcribe_model_load_params_init(transcribe_model_load_params*);
int transcribe_model_load_file(const char* path, const transcribe_model_load_params*, transcribe_model** out);
void transcribe_model_free(transcribe_model*);
void transcribe_session_params_init(transcribe_session_params*);
int transcribe_session_init(transcribe_model*, const transcribe_session_params*, transcribe_session** out);
void transcribe_session_free(transcribe_session*);
void transcribe_run_params_init(transcribe_run_params*);
int transcribe_run(transcribe_session*, const float* pcm, size_t samples, const transcribe_run_params*);
const char* transcribe_full_text(const transcribe_session*);
int transcribe_stream_begin(transcribe_session*, const transcribe_run_params*, const transcribe_stream_params*);
int transcribe_stream_feed(transcribe_session*, const float* pcm, size_t samples, transcribe_stream_update*);
int transcribe_stream_finalize(transcribe_session*, transcribe_stream_update*);
void transcribe_stream_text_init(transcribe_stream_text*);
int transcribe_stream_get_text(transcribe_session*, transcribe_stream_text*);
void transcribe_stream_reset(transcribe_session*);
