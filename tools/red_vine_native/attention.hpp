#pragma once
// Inference for the small shared actor-critic Transformer. The PyTorch trainer
// uses these same dense rows and the same pre-RMSNorm self-attention block.
// Input: state, public inventory and candidate actions, with no padding at runtime.
#include <algorithm>
#include <cmath>
#include <stdexcept>
#if defined(__AVX2__)
#include <immintrin.h>
#endif

namespace rv {
constexpr int token_width = 48;
constexpr int token_limit = 64;
constexpr int max_options = 24;
struct Token {
    float kind = 0, id = 0, other = 0, prior = 0;
    float x[token_width - 4]{};
};
static_assert(sizeof(Token) == sizeof(float) * token_width);

struct Sequence {
    Token rows[token_limit];
    int length = 0, first = 0;
    Token& add(int kind, int id = 0, int other = 0) {
        if (length == token_limit || unsigned(kind) >= 32 || unsigned(id) >= 128 || unsigned(other) >= 128)
            throw std::invalid_argument("invalid policy token");
        auto& t = rows[length++];
        t.kind = float(kind);
        t.id = float(id);
        t.other = float(other);
        return t;
    }
};

struct Attention {
    static constexpr int D = 32, H = D / 2, F = 2 * D;
    static constexpr int weights =
        (32 + 128 + 128 + token_width - 4) * D + 3 * D * D + D * D + D * F + F * D + 3 * D + 3;
    const float* params = nullptr;

    template <int N> static inline void add(float* y, const float* w, float x) {
#if defined(__AVX2__) && (defined(__FMA__) || defined(_MSC_VER))
        const auto m = _mm256_set1_ps(x);
        for (int k = 0; k < N; k += 8) {
            auto t = _mm256_loadu_ps(y + k);
            _mm256_storeu_ps(y + k, _mm256_fmadd_ps(m, _mm256_loadu_ps(w + k), t));
        }
#else
        for (int k = 0; k < N; ++k)
            y[k] += w[k] * x;
#endif
    }
    template <int N> static inline float dot(const float* a, const float* b) {
#if defined(__AVX2__)
        auto s = _mm256_setzero_ps();
        for (int k = 0; k < N; k += 8)
            s = _mm256_add_ps(s, _mm256_mul_ps(_mm256_loadu_ps(a + k), _mm256_loadu_ps(b + k)));
        auto v = _mm_add_ps(_mm256_extractf128_ps(s, 1), _mm256_castps256_ps128(s));
        v = _mm_add_ps(v, _mm_movehl_ps(v, v));
        return _mm_cvtss_f32(_mm_add_ss(v, _mm_shuffle_ps(v, v, 1)));
#else
        float y = 0;
        for (int k = 0; k < N; ++k)
            y += a[k] * b[k];
        return y;
#endif
    }
    static inline float norm(const float* x) { return 1.f / std::sqrt(dot<D>(x, x) / D + 1e-5f); }
    // Returns residual action logits, log-odds of eventual loss and score value.
    void predict(const Sequence& s, float* logits, float& risk, float& value) const {
        if (!params || s.first < 1 || s.first >= s.length || s.length - s.first > max_options)
            throw std::invalid_argument("invalid attention input");
        const float* embed = params;
        const float* numeric = embed + (32 + 128 + 128) * D;
        const float* proj = numeric + (token_width - 4) * D;
        const float* combine = proj + 3 * D * D;
        const float* up = combine + D * D;
        const float* down = up + D * F;
        const float* output = down + F * D;
        const float* bias = output + 3 * D;
        alignas(32) float h[token_limit][D], kv[token_limit][3 * D];
        for (int i = 0; i < s.length; ++i) {
            const auto& t = s.rows[i];
            float* v = h[i];
            std::copy_n(embed + int(t.kind) * D, D, v);
            if (t.id) add<D>(v, embed + (32 + int(t.id)) * D, 1);
            if (t.other) add<D>(v, embed + (160 + int(t.other)) * D, 1);
            for (int j = 0; j < token_width - 4; ++j)
                if (t.x[j] != 0) add<D>(v, numeric + j * D, t.x[j]);
            std::fill_n(kv[i], 3 * D, 0.f);
            const float scale = norm(v);
            for (int k = 0; k < D; ++k)
                add<3 * D>(kv[i], proj + k * 3 * D, scale * v[k]);
        }
        // Only the global token and action positions feed output heads.
        for (int i = 0; i < s.length; i = i == 0 ? s.first : i + 1) {
            float ctx[D] = {};
            for (int j = 0; j < D; j += H) {
                float a[token_limit], high = -1e30f;
                for (int k = 0; k < s.length; ++k) {
                    a[k] = dot<H>(kv[i] + j, kv[k] + D + j) * .25f;
                    high = std::max(high, a[k]);
                }
                float sum = 0;
                for (int k = 0; k < s.length; ++k) {
                    float weight = std::exp(a[k] - high);
                    add<H>(ctx + j, kv[k] + 2 * D + j, weight);
                    sum += weight;
                }
                for (int k = 0; k < H; ++k)
                    ctx[k + j] /= sum;
            }
            float* v = h[i];
            for (int k = 0; k < D; ++k)
                add<D>(v, combine + k * D, ctx[k]);
            float z[F] = {};
            const float scale = norm(v);
            for (int k = 0; k < D; ++k)
                add<F>(z, up + k * F, v[k] * scale);
            for (int k = 0; k < F; ++k)
                if (z[k] > 0) add<D>(v, down + k * D, z[k]);
            if (i == 0) {
                risk = dot<D>(v, output + D) + bias[1];
                value = dot<D>(v, output + 2 * D) + bias[2];
            } else {
                logits[i - s.first] = dot<D>(v, output) + bias[0];
            }
        }
    }
};
} // namespace rv
