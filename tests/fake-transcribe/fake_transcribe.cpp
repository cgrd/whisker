// SPDX-License-Identifier: MIT
// Decodes text sent as tones (scripts/deck-e2e.py encodes it), so what Whisker types depends on
// the audio it really captured: a late start, an early stop or a dropout changes the text.
// Each byte is two tones, high nibble first, 100 ms each with a 50 ms gap.
#include <transcribe.h>
#include <cmath>
#include <string>

struct transcribe_model {};
struct transcribe_session { std::string text; };

namespace {

constexpr double kPi = 3.14159265358979323846;
constexpr int kRate = 16000;
constexpr size_t kFrame = 160;
constexpr double kBaseHz = 600, kStepHz = 200;
constexpr int kMinFrames = 5;

double toneShare(const float* x, double hz, double energy) {
    double c = 2 * std::cos(2 * kPi * hz / kRate), s1 = 0, s2 = 0;
    for (size_t i = 0; i < kFrame; ++i) {
        double s = x[i] + c * s1 - s2;
        s2 = s1;
        s1 = s;
    }
    return (s1 * s1 + s2 * s2 - c * s1 * s2) / (energy * kFrame / 2);
}

int frameTone(const float* x) {
    double energy = 0;
    for (size_t i = 0; i < kFrame; ++i) energy += x[i] * x[i];
    if (energy / kFrame < 1e-3) return -1;
    int best = -1;
    double share = 0.6;
    for (int n = 0; n < 16; ++n) {
        double s = toneShare(x, kBaseHz + n * kStepHz, energy);
        if (s > share) { share = s; best = n; }
    }
    return best;
}

std::string decode(const float* pcm, size_t samples) {
    std::string nibbles;
    int current = -1, run = 0;
    for (size_t at = 0; at + kFrame <= samples; at += kFrame) {
        int tone = frameTone(pcm + at);
        run = tone == current ? run + 1 : 1;
        current = tone;
        if (tone >= 0 && run == kMinFrames) nibbles += static_cast<char>(tone);
    }
    std::string text;
    for (size_t i = 0; i + 1 < nibbles.size(); i += 2)
        text += static_cast<char>(nibbles[i] << 4 | nibbles[i + 1]);
    return text;
}

} // namespace

void transcribe_backend_init_params_init(transcribe_backend_init_params* p) { *p = {}; }
int transcribe_init_backends_ex(const transcribe_backend_init_params*) { return 0; }
void transcribe_model_load_params_init(transcribe_model_load_params* p) { *p = {}; }
int transcribe_model_load_file(const char*, const transcribe_model_load_params*, transcribe_model** out) {
    *out = new transcribe_model;
    return 0;
}
void transcribe_model_free(transcribe_model* m) { delete m; }
void transcribe_session_params_init(transcribe_session_params* p) { *p = {}; }
int transcribe_session_init(transcribe_model*, const transcribe_session_params*, transcribe_session** out) {
    *out = new transcribe_session;
    return 0;
}
void transcribe_session_free(transcribe_session* s) { delete s; }
void transcribe_run_params_init(transcribe_run_params* p) { *p = {}; }
int transcribe_run(transcribe_session* s, const float* pcm, size_t samples, const transcribe_run_params*) {
    s->text = decode(pcm, samples);
    return 0;
}
const char* transcribe_full_text(const transcribe_session* s) { return s->text.c_str(); }
int transcribe_stream_begin(transcribe_session*, const transcribe_run_params*, const transcribe_stream_params*) { return 1; }
int transcribe_stream_feed(transcribe_session*, const float*, size_t, transcribe_stream_update*) { return 1; }
int transcribe_stream_finalize(transcribe_session*, transcribe_stream_update*) { return 1; }
void transcribe_stream_text_init(transcribe_stream_text* t) { *t = {}; }
int transcribe_stream_get_text(transcribe_session*, transcribe_stream_text*) { return 1; }
void transcribe_stream_reset(transcribe_session*) {}
