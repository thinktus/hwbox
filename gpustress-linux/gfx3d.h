/* 3D graphics stress (Direct3D 11).
 *
 * Why this exists: the compute loads in gpustress.cpp are CUDA kernels, and on
 * WDDM those are scheduled on the Compute/CUDA engine. Windows' Task Manager
 * draws the *3D* engine by default, so a perfectly saturated CUDA burn-in can
 * show "3D 30%" and look broken. The only way to move that counter is to submit
 * real graphics work: rasterised triangles with a pixel shader, through the
 * same D3D queue the desktop itself uses.
 *
 * Design rules, in the order they mattered:
 *   1. The GPU must never run dry. A tight loop that waits for the previous
 *      frame to finish would leave the engine idle between frames, so the loop
 *      keeps two frames in flight (event queries) and only blocks when the
 *      third would start.
 *   2. The GPU must be the bottleneck, not the CPU. One heavy pixel shader
 *      over a full-screen triangle, repeated N passes per frame, is far more
 *      work than it takes to submit it.
 *   3. Never trip TDR. Windows kills a device that does not respond for two
 *      seconds, so the per-frame cost is steered into a 25-90 ms band by an
 *      adaptive controller that predicts the cost of every step up.
 *   4. "Stress without verification is not a test" (the rule the rest of this
 *      tool follows). A small integer-hash signature is rendered next to the
 *      load, read back and compared byte for byte with a CPU reference.
 */
#ifndef GFX3D_H
#define GFX3D_H

#include <atomic>
#include <string>

struct GfxOptions {
    int  width  = 1920;
    int  height = 1080;
    int  iters  = 0;      /* pixel-shader loop count; 0 = adaptive */
    int  passes = 0;      /* full-screen draws per frame;  0 = adaptive */
    bool window = false;  /* show the render target instead of drawing hidden */
    int  verify_every = 5;/* seconds between signature read-backs; 0 = off */
    double max_seconds = 0; /* 0 = until *stop turns true */
    /* Which adapter. The CUDA device name is matched against the DXGI adapter
     * description first; ordinal is the fallback when the names do not line up
     * (identical cards, or a name the driver spells differently). */
    std::string name_hint;
    int  ordinal = 0;
};

struct GfxStats {
    bool   ok = false;
    std::string errmsg;
    std::string adapter;
    unsigned vendor_id = 0, device_id = 0;

    unsigned long long frames = 0;
    double elapsed = 0;
    double fps = 0;
    double avg_ms = 0, min_ms = 0, max_ms = 0;
    double gpix_s = 0;             /* shaded pixels per second */

    int width = 0, height = 0;
    int passes = 0, iters = 0;     /* values in use when the run ended */
    int max_passes = 0, max_iters = 0;

    long long verify_runs = 0;
    long long verify_bad  = 0;     /* pixels whose signature did not match */
    bool   device_lost = false;
};

/* Called about once a second from the render thread, so the caller can sample
 * NVML and print a progress line without a second thread. */
typedef void (*GfxTick)(void *user, const GfxStats &st);

/* True when D3D11 and a shader compiler are both reachable on this machine. */
bool gfx3d_available(std::string &why);

/* Runs until *stop turns true or the D3D device dies. Never throws; on any
 * failure `out.errmsg` says why and the return value is false. */
bool gfx3d_run(const GfxOptions &o, const std::atomic<bool> *stop,
               GfxTick tick, void *user, GfxStats &out);

#endif /* GFX3D_H */
