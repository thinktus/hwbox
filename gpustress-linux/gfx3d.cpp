/* 3D graphics stress, Direct3D 11. See gfx3d.h for why this exists.
 *
 * Nothing here links against the CUDA driver: this mode is pure graphics, and
 * the only thing it borrows from CUDA is the card's name, used to pick the
 * matching DXGI adapter. d3d11.dll / dxgi.dll are imported normally (they ship
 * with Windows 8 and later, so they are not a dependency the user can break),
 * while the shader compiler is loaded at run time and the mode degrades to a
 * clear error message when it is missing. */

#include "gfx3d.h"

#ifdef _WIN32

/* windows.h defines min/max as macros, which would eat std::min / std::max */
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN

#include <windows.h>
#include <d3d11.h>
#include <d3d11_4.h>
#include <dxgi1_2.h>
#include <d3dcompiler.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <vector>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")

/* ---------------------------------------------------------------- helpers */

static double qpc_now()
{
    static LARGE_INTEGER freq = { 0 };
    if (!freq.QuadPart) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return (double)t.QuadPart / (double)freq.QuadPart;
}

static std::string narrow(const wchar_t *w)
{
    if (!w) return std::string();
    int n = WideCharToMultiByte(CP_UTF8, 0, w, -1, nullptr, 0, nullptr, nullptr);
    if (n <= 1) return std::string();
    std::string s(n - 1, 0);
    WideCharToMultiByte(CP_UTF8, 0, w, -1, &s[0], n, nullptr, nullptr);
    return s;
}

static std::string lower(std::string s)
{
    for (auto &c : s) if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
    return s;
}

/* The signature hash. Written twice on purpose: this CPU copy and the HLSL one
 * below have to agree bit for bit, so neither may be "improved" alone. */
static unsigned sig_hash(unsigned x)
{
    x ^= x >> 16; x *= 0x7feb352du;
    x ^= x >> 15; x *= 0x846ca68bu;
    x ^= x >> 16;
    return x;
}
static unsigned sig_pixel(unsigned x, unsigned y, unsigned seed)
{
    return sig_hash(x * 0x9E3779B9u + y * 0x85EBCA6Bu + seed);
}

/* ---------------------------------------------------------------- shaders */

static const char *kVS =
    "struct VSOut { float4 pos : SV_Position; };\n"
    "VSOut VSMain(uint id : SV_VertexID) {\n"
    "    VSOut o;\n"
    "    float x = (id == 1u) ? 3.0f : -1.0f;\n"
    "    float y = (id == 2u) ? 3.0f : -1.0f;\n"
    "    o.pos = float4(x, y, 0.0f, 1.0f);\n"
    "    return o;\n"
    "}\n";

/* One full-screen triangle per pass. The loop body is deliberately cheap to
 * compile and expensive to execute: frac keeps the values bounded (no NaN
 * runaway, no denormals), sqrt and the dot product keep the ALU busy, and the
 * swizzle stops the compiler from collapsing the chain. The bound is a uniform
 * so the controller can raise the load without recompiling. */
static const char *kPSHeavy =
    "cbuffer C : register(b0) { uint g_iters; uint g_seed; float g_a; float g_b; };\n"
    "float4 PSMain(float4 pos : SV_Position) : SV_TARGET {\n"
    "    float3 v = float3(pos.x * 0.001f + g_a, pos.y * 0.001f + g_b,\n"
    "                      (float)(g_seed & 1023u) * 0.001f);\n"
    "    float acc = 0.0f;\n"
    "    [loop]\n"
    "    for (uint i = 0u; i < g_iters; ++i) {\n"
    "        v = frac(v * 1.37f + 0.5f);\n"
    "        acc += dot(v, v) + sqrt(v.x + 0.001f);\n"
    "        v = v.zxy;\n"
    "    }\n"
    "    return float4(frac(acc), frac(acc * 0.5f), frac(acc * 0.25f), 1.0f);\n"
    "}\n";

/* Same shape, integer only, so the CPU can reproduce it exactly. */
static const char *kPSSig =
    "cbuffer C : register(b0) { uint g_iters; uint g_seed; float g_a; float g_b; };\n"
    "uint h32(uint x) {\n"
    "    x ^= x >> 16; x *= 0x7feb352du;\n"
    "    x ^= x >> 15; x *= 0x846ca68bu;\n"
    "    x ^= x >> 16; return x;\n"
    "}\n"
    "float4 PSSig(float4 pos : SV_Position) : SV_TARGET {\n"
    "    uint x = (uint)pos.x;\n"
    "    uint y = (uint)pos.y;\n"
    "    uint h = h32(x * 0x9E3779B9u + y * 0x85EBCA6Bu + g_seed);\n"
    "    return float4((float)(h & 255u) / 255.0f, (float)((h >> 8) & 255u) / 255.0f,\n"
    "                  (float)((h >> 16) & 255u) / 255.0f, (float)((h >> 24) & 255u) / 255.0f);\n"
    "}\n";

/* ---------------------------------------------------------------- compiler */

typedef HRESULT (WINAPI *PFN_D3DCompile)(LPCVOID, SIZE_T, LPCSTR,
                                         const D3D_SHADER_MACRO *, ID3DInclude *,
                                         LPCSTR, LPCSTR, UINT, UINT,
                                         ID3DBlob **, ID3DBlob **);

static PFN_D3DCompile g_compile = nullptr;
static std::once_flag g_compileOnce;

static bool load_compiler()
{
    std::call_once(g_compileOnce, []() {
        const wchar_t *cands[] = { L"d3dcompiler_47.dll", L"d3dcompiler_46.dll",
                                   L"d3dcompiler_45.dll", L"d3dcompiler_43.dll" };
        for (const wchar_t *c : cands) {
            HMODULE h = LoadLibraryW(c);
            if (!h) continue;
            g_compile = (PFN_D3DCompile)GetProcAddress(h, "D3DCompile");
            if (g_compile) break;
            FreeLibrary(h);
        }
    });
    return g_compile != nullptr;
}

static bool compile(const char *src, const char *entry, const char *target,
                    ID3DBlob **out, std::string &err)
{
    ID3DBlob *blob = nullptr, *log = nullptr;
    HRESULT hr = g_compile(src, strlen(src), nullptr, nullptr, nullptr, entry, target,
                           D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &blob, &log);
    if (FAILED(hr)) {
        err = std::string("shader compile failed (") + target + "): ";
        if (log && log->GetBufferPointer())
            err += std::string((const char *)log->GetBufferPointer(),
                               std::min<size_t>(log->GetBufferSize(), 400));
        else
            err += "no compiler output";
        if (log) log->Release();
        if (blob) blob->Release();
        return false;
    }
    if (log) log->Release();
    *out = blob;
    return true;
}

/* ---------------------------------------------------------------- window */

static const wchar_t *kWndClass = L"gpustress_gfx_target";
static std::once_flag g_wndOnce;

static void register_class()
{
    std::call_once(g_wndOnce, []() {
        WNDCLASSEXW wc;
        ZeroMemory(&wc, sizeof wc);
        wc.cbSize = sizeof wc;
        wc.lpfnWndProc = DefWindowProcW;
        wc.hInstance = GetModuleHandleW(nullptr);
        wc.lpszClassName = kWndClass;
        RegisterClassExW(&wc);
    });
}

/* ---------------------------------------------------------------- adapter */

struct Adapter {
    IDXGIAdapter1 *ad = nullptr;
    DXGI_ADAPTER_DESC1 desc{};
};

static bool pick_adapter(const GfxOptions &o, Adapter &out, std::string &err)
{
    IDXGIFactory1 *factory = nullptr;
    HRESULT hr = CreateDXGIFactory1(__uuidof(IDXGIFactory1), (void **)&factory);
    if (FAILED(hr) || !factory) { err = "CreateDXGIFactory1 failed"; return false; }

    std::vector<Adapter> nv;
    for (UINT i = 0;; ++i) {
        IDXGIAdapter1 *ad = nullptr;
        if (factory->EnumAdapters1(i, &ad) != S_OK || !ad) break;
        DXGI_ADAPTER_DESC1 d{};
        if (FAILED(ad->GetDesc1(&d))) { ad->Release(); continue; }
        if (d.VendorId != 0x10DE) { ad->Release(); continue; }   /* NVIDIA only */
        Adapter a; a.ad = ad; a.desc = d;
        nv.push_back(a);
    }
    factory->Release();

    if (nv.empty()) {
        err = "no NVIDIA adapter is visible to Direct3D (driver not loaded?)";
        return false;
    }

    /* Name first: the CUDA device name and the DXGI description agree on every
     * card seen so far, and that is the only reliable link between the two
     * enumerations. Ordinal is the fallback for identical cards. */
    int pick = -1;
    if (!o.name_hint.empty()) {
        std::string want = lower(o.name_hint);
        for (size_t i = 0; i < nv.size(); ++i) {
            std::string have = lower(narrow(nv[i].desc.Description));
            if (have.find(want) != std::string::npos ||
                want.find(have) != std::string::npos) { pick = (int)i; break; }
        }
    }
    if (pick < 0) pick = (o.ordinal >= 0 && o.ordinal < (int)nv.size()) ? o.ordinal : 0;

    for (size_t i = 0; i < nv.size(); ++i)
        if ((int)i != pick) nv[i].ad->Release();

    out = nv[pick];
    return true;
}

/* ---------------------------------------------------------------- the run */

struct CbData {
    unsigned iters;
    unsigned seed;
    float    a;
    float    b;
};

bool gfx3d_available(std::string &why)
{
    HMODULE d3d = LoadLibraryW(L"d3d11.dll");
    if (!d3d) { why = "d3d11.dll not found (needs Windows 8 or later)"; return false; }
    FreeLibrary(d3d);
    if (!load_compiler()) {
        why = "no HLSL compiler (d3dcompiler_47.dll) - install the DirectX runtime";
        return false;
    }
    return true;
}

bool gfx3d_run(const GfxOptions &o, const std::atomic<bool> *stop,
               GfxTick tick, void *user, GfxStats &out)
{
    out = GfxStats();
    std::string err;

    if (!load_compiler()) {
        out.errmsg = "no HLSL compiler (d3dcompiler_47.dll) on this machine";
        return false;
    }

    const int W = std::max(64, std::min(o.width,  16384));
    const int H = std::max(64, std::min(o.height, 16384));
    out.width = W; out.height = H;

    Adapter ad;
    if (!pick_adapter(o, ad, err)) { out.errmsg = err; return false; }
    out.adapter   = narrow(ad.desc.Description);
    out.vendor_id = ad.desc.VendorId;
    out.device_id = ad.desc.DeviceId;

    HWND hwnd = nullptr;
    if (o.window) {
        register_class();
        hwnd = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, kWndClass,
                               L"gpustress 3D", WS_POPUP, 0, 0, W, H,
                               nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
        if (!hwnd) {
            ad.ad->Release();
            out.errmsg = "cannot create the render window";
            return false;
        }
        ShowWindow(hwnd, SW_SHOWNOACTIVATE);
    }

    ID3D11Device *dev = nullptr;
    ID3D11DeviceContext *ctx = nullptr;
    IDXGISwapChain *swap = nullptr;
    D3D_FEATURE_LEVEL got = D3D_FEATURE_LEVEL_10_0;
    const D3D_FEATURE_LEVEL want[] = { D3D_FEATURE_LEVEL_11_0,
                                       D3D_FEATURE_LEVEL_10_1,
                                       D3D_FEATURE_LEVEL_10_0 };

    HRESULT hr = S_OK;
    if (hwnd) {
        DXGI_SWAP_CHAIN_DESC scd;
        ZeroMemory(&scd, sizeof scd);
        scd.BufferDesc.Width  = (UINT)W;
        scd.BufferDesc.Height = (UINT)H;
        scd.BufferDesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        scd.BufferDesc.RefreshRate.Numerator   = 60;
        scd.BufferDesc.RefreshRate.Denominator = 1;
        scd.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        scd.BufferCount = 2;
        scd.OutputWindow = hwnd;
        scd.SampleDesc.Count = 1;
        scd.Windowed = TRUE;
        scd.SwapEffect = DXGI_SWAP_EFFECT_DISCARD;
        hr = D3D11CreateDeviceAndSwapChain(ad.ad, D3D_DRIVER_TYPE_UNKNOWN, nullptr, 0,
                                           want, 3, D3D11_SDK_VERSION, &scd, &swap,
                                           &dev, &got, &ctx);
    } else {
        /* Offscreen by default. Present() on a hidden window is paced by the
         * desktop compositor (roughly 60 Hz, sometimes less), so most of the
         * frame time the adaptive controller measures is waiting, not GPU work:
         * the load stops climbing and Task Manager shows ~30 % 3D on a fast
         * card like the GTX 1070. Rendering into a plain texture and pacing on
         * the fence measures the GPU's own throughput; an offscreen draw still
         * runs on the same 3D engine that Task Manager graphs. */
        hr = D3D11CreateDevice(ad.ad, D3D_DRIVER_TYPE_UNKNOWN, nullptr, 0,
                               want, 3, D3D11_SDK_VERSION, &dev, &got, &ctx);
    }
    ad.ad->Release();
    if (FAILED(hr) || !dev || !ctx) {
        if (hwnd) DestroyWindow(hwnd);
        char b[64];
        snprintf(b, sizeof b, "0x%08lx", (unsigned long)hr);
        out.errmsg = std::string("D3D11 device creation failed (hr=") + b + ")";
        return false;
    }

    /* heavy target: the swap chain back buffer when a window was asked for,
     * otherwise an offscreen texture submitted with Flush() + fence */
    ID3D11Texture2D *heavyTex = nullptr;
    ID3D11RenderTargetView *rtvHeavy = nullptr;
    if (swap && SUCCEEDED(swap->GetBuffer(0, __uuidof(ID3D11Texture2D), (void **)&heavyTex)))
        dev->CreateRenderTargetView(heavyTex, nullptr, &rtvHeavy);
    if (!rtvHeavy) {
        D3D11_TEXTURE2D_DESC td;
        ZeroMemory(&td, sizeof td);
        td.Width = (UINT)W; td.Height = (UINT)H;
        td.MipLevels = 1; td.ArraySize = 1;
        td.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        td.SampleDesc.Count = 1;
        td.Usage = D3D11_USAGE_DEFAULT;
        td.BindFlags = D3D11_BIND_RENDER_TARGET;
        ID3D11Texture2D *off = nullptr;
        if (FAILED(dev->CreateTexture2D(&td, nullptr, &off)) ||
            FAILED(dev->CreateRenderTargetView(off, nullptr, &rtvHeavy))) {
            if (off) off->Release();
            if (heavyTex) { heavyTex->Release(); heavyTex = nullptr; }
            if (swap) { swap->Release(); swap = nullptr; }
            dev->Release(); ctx->Release();
            if (hwnd) DestroyWindow(hwnd);
            out.errmsg = "cannot create the render target";
            return false;
        }
        if (heavyTex) { heavyTex->Release(); heavyTex = nullptr; }
        if (swap)     { swap->Release();     swap = nullptr; }
        if (hwnd)     { DestroyWindow(hwnd); hwnd = nullptr; }
        heavyTex = off;
    }

    /* signature target: 64x64, read back through a staging copy */
    const int SIG = 64;
    D3D11_TEXTURE2D_DESC sd;
    ZeroMemory(&sd, sizeof sd);
    sd.Width = SIG; sd.Height = SIG;
    sd.MipLevels = 1; sd.ArraySize = 1;
    sd.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    sd.SampleDesc.Count = 1;
    sd.Usage = D3D11_USAGE_DEFAULT;
    sd.BindFlags = D3D11_BIND_RENDER_TARGET;
    ID3D11Texture2D *sigTex = nullptr, *sigStage = nullptr;
    ID3D11RenderTargetView *rtvSig = nullptr;
    dev->CreateTexture2D(&sd, nullptr, &sigTex);
    if (sigTex) dev->CreateRenderTargetView(sigTex, nullptr, &rtvSig);
    sd.Usage = D3D11_USAGE_STAGING;
    sd.BindFlags = 0;
    sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    dev->CreateTexture2D(&sd, nullptr, &sigStage);

    ID3DBlob *vsBlob = nullptr, *psBlob = nullptr, *sigBlob = nullptr;
    ID3D11VertexShader *vs = nullptr;
    ID3D11PixelShader *psHeavy = nullptr, *psSig = nullptr;
    bool shadersOk = compile(kVS, "VSMain", "vs_4_0", &vsBlob, err) &&
                     compile(kPSHeavy, "PSMain", "ps_4_0", &psBlob, err) &&
                     compile(kPSSig, "PSSig", "ps_4_0", &sigBlob, err);
    if (shadersOk) {
        shadersOk = SUCCEEDED(dev->CreateVertexShader(vsBlob->GetBufferPointer(),
                                                      vsBlob->GetBufferSize(), nullptr, &vs)) &&
                    SUCCEEDED(dev->CreatePixelShader(psBlob->GetBufferPointer(),
                                                     psBlob->GetBufferSize(), nullptr, &psHeavy));
        if (shadersOk && sigBlob)
            shadersOk = SUCCEEDED(dev->CreatePixelShader(sigBlob->GetBufferPointer(),
                                                         sigBlob->GetBufferSize(), nullptr, &psSig));
    }
    if (vsBlob) vsBlob->Release();
    if (psBlob) psBlob->Release();
    if (sigBlob) sigBlob->Release();
    if (!shadersOk || !vs || !psHeavy || !psSig) {
        if (err.empty()) err = "cannot create the shaders";
        out.errmsg = err;
        if (vs) vs->Release();
        if (psHeavy) psHeavy->Release();
        if (psSig) psSig->Release();
        if (rtvSig) rtvSig->Release();
        if (sigTex) sigTex->Release();
        if (sigStage) sigStage->Release();
        rtvHeavy->Release();
        if (heavyTex) heavyTex->Release();
        if (swap) swap->Release();
        dev->Release(); ctx->Release();
        if (hwnd) DestroyWindow(hwnd);
        return false;
    }

    D3D11_BUFFER_DESC bd;
    ZeroMemory(&bd, sizeof bd);
    bd.ByteWidth = sizeof(CbData);
    bd.Usage = D3D11_USAGE_DYNAMIC;
    bd.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    bd.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    ID3D11Buffer *cb = nullptr;
    if (FAILED(dev->CreateBuffer(&bd, nullptr, &cb))) {
        out.errmsg = "cannot create the constant buffer";
        vs->Release(); psHeavy->Release(); psSig->Release();
        if (rtvSig) rtvSig->Release();
        if (sigTex) sigTex->Release();
        if (sigStage) sigStage->Release();
        rtvHeavy->Release();
        if (heavyTex) heavyTex->Release();
        if (swap) swap->Release();
        dev->Release(); ctx->Release();
        if (hwnd) DestroyWindow(hwnd);
        return false;
    }

    /* Two frames in flight. A fence is the clean way to ask "has the GPU really
     * finished this one yet": the loop stays ahead of the GPU without queueing
     * work forever. Without a fence (Windows 8.1) the swap chain's own
     * back-pressure does the same job, just less precisely. */
    ID3D11Fence *fence = nullptr;
    ID3D11DeviceContext4 *ctx4 = nullptr;
    {
        ID3D11Device5 *dev5 = nullptr;
        if (SUCCEEDED(dev->QueryInterface(__uuidof(ID3D11Device5), (void **)&dev5)) && dev5) {
            dev5->CreateFence(0, D3D11_FENCE_FLAG_NONE, __uuidof(ID3D11Fence), (void **)&fence);
            dev5->Release();
        }
        if (fence)
            ctx->QueryInterface(__uuidof(ID3D11DeviceContext4), (void **)&ctx4);
        if (!ctx4 && fence) { fence->Release(); fence = nullptr; }
    }
    /* how many frames may be queued ahead of the GPU. Three keeps the engine
     * fed through the short CPU-side gaps (constant buffer update, the
     * signature read-back) without letting the queue grow without bound. */
    const int INFLIGHT = 3;
    const int RING = INFLIGHT + 1;
    UINT64 fenceValue = 0;
    UINT64 signalled[RING] = { 0, 0, 0, 0 };

    /* No fence (before Windows 10) and no swap chain: Flush() alone provides no
     * back-pressure, so the CPU loop would race ahead, mis-read the frame time
     * as tiny and ramp the load to a frame long enough to trip TDR. Event
     * queries give the same "wait for the oldest frame" pacing there. */
    ID3D11Query *evq[RING] = {};
    bool use_evq = (!fence && !swap);
    if (use_evq) {
        D3D11_QUERY_DESC qd;
        ZeroMemory(&qd, sizeof qd);
        qd.Query = D3D11_QUERY_EVENT;
        for (int i = 0; i < RING; ++i) {
            if (FAILED(dev->CreateQuery(&qd, &evq[i])) || !evq[i]) {
                evq[i] = nullptr;
                use_evq = false;
            }
        }
    }

    if (getenv("GPS_GFX_DEBUG"))
        fprintf(stderr, "[gfx] adapter=%s swap=%p rtv=%p sig=%p fence=%p level=0x%x\n",
                out.adapter.c_str(), (void *)swap, (void *)rtvHeavy, (void *)rtvSig,
                (void *)fence, (unsigned)got);

    D3D11_VIEWPORT vpHeavy = { 0.0f, 0.0f, (float)W, (float)H, 0.0f, 1.0f };
    D3D11_VIEWPORT vpSig   = { 0.0f, 0.0f, (float)SIG, (float)SIG, 0.0f, 1.0f };

    /* The default rasterizer culls back faces, and the full-screen triangle is
     * wound counter-clockwise - so without this every draw is thrown away and
     * the GPU sits idle at a few thousand "frames" per second. */
    D3D11_RASTERIZER_DESC rd;
    ZeroMemory(&rd, sizeof rd);
    rd.FillMode = D3D11_FILL_SOLID;
    rd.CullMode = D3D11_CULL_NONE;
    rd.DepthClipEnable = TRUE;
    ID3D11RasterizerState *rstate = nullptr;
    dev->CreateRasterizerState(&rd, &rstate);

    ctx->IASetInputLayout(nullptr);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->PSSetShader(psHeavy, nullptr, 0);
    ctx->PSSetConstantBuffers(0, 1, &cb);
    ctx->OMSetRenderTargets(1, &rtvHeavy, nullptr);
    ctx->RSSetViewports(1, &vpHeavy);
    if (rstate) ctx->RSSetState(rstate);

    /* adaptive load: start deliberately small and climb, predicting the cost of
     * every step so a slow card never gets a single frame long enough to trip
     * the two-second TDR watchdog */
    int passes = o.passes > 0 ? o.passes : 1;
    int iters  = o.iters  > 0 ? o.iters  : 8;
    const bool adaptive = (o.passes <= 0) || (o.iters <= 0);
    const double TARGET_LO = 25.0, TARGET_HI = 90.0;
    const int MAX_PASSES = 64, MAX_ITERS = 512, MIN_ITERS = 8;

    out.passes = passes; out.iters = iters;
    out.max_passes = passes; out.max_iters = iters;

    const double t0 = qpc_now();
    double lastFrame = t0, lastTick = t0, lastVerify = t0;
    double sumMs = 0; double minMs = 1e9, maxMs = 0;
    double emaMs = 0;
    int    cooldown = 0;
    double pixels = 0;
    unsigned long long frame = 0;
    bool quit = false;

    while (!quit && (!stop || !stop->load())) {
        if (o.max_seconds > 0 && (qpc_now() - t0) >= o.max_seconds) break;
        const double now = qpc_now();
        const double ms = (now - lastFrame) * 1000.0;
        lastFrame = now;
        if (frame > 0) {
            sumMs += ms;
            if (ms < minMs) minMs = ms;
            if (ms > maxMs) maxMs = ms;

            if (adaptive) {
                /* steer on a smoothed frame time: a single slow frame is usually
                 * the queue draining, not the load being wrong, and reacting to
                 * it makes the load oscillate */
                emaMs = (frame == 1) ? ms : emaMs * 0.7 + ms * 0.3;
                if (cooldown > 0) cooldown--;
                else if (emaMs < TARGET_LO) {
                    /* Scale multiplicatively. A fast card (GTX 1070 at 1080p)
                     * starts around 0.2 ms/frame at 1 pass x 8 iters, so adding
                     * one pass every few frames would spend seconds under-load
                     * and then stop at the pass cap. Cap the step at 2x and at
                     * 1.5*TARGET_LO/ema: one step can never land far past the
                     * target (TDR is 2 s, target is 25-40 ms). */
                    double factor = (TARGET_LO * 1.5) / std::max(emaMs, 0.05);
                    if (factor > 2.0) factor = 2.0;
                    if (factor < 1.05) factor = 1.05;
                    bool grew = false;
                    if (passes < MAX_PASSES) {
                        int np = (int)std::ceil((double)passes * factor);
                        if (np <= passes) np = passes + 1;
                        if (np > MAX_PASSES) np = MAX_PASSES;
                        passes = np; grew = true;
                    } else if (iters < MAX_ITERS) {
                        int ni = (int)std::ceil((double)iters * factor);
                        if (ni <= iters) ni = iters + 1;
                        if (ni > MAX_ITERS) ni = MAX_ITERS;
                        iters = ni; grew = true;
                    }
                    if (grew) cooldown = 2;
                } else if (emaMs > TARGET_HI) {
                    /* Overshoot (another context started, clocks changed): back
                     * off proportionally instead of waiting for a full oscillation. */
                    double factor = (TARGET_HI * 0.7) / emaMs;
                    if (factor < 0.05) factor = 0.05;
                    if (iters > MIN_ITERS)
                        iters = std::max(MIN_ITERS, (int)std::floor((double)iters * factor));
                    else if (passes > 1)
                        passes = std::max(1, (int)std::floor((double)passes * factor));
                    cooldown = 6;
                }
                if (passes > out.max_passes) out.max_passes = passes;
                if (iters  > out.max_iters)  out.max_iters  = iters;
                out.passes = passes; out.iters = iters;
            }
        }

        /* keep INFLIGHT frames queued: wait only for the oldest one */
        if (fence && frame >= (unsigned long long)INFLIGHT) {
            UINT64 want = signalled[(frame - INFLIGHT) % RING];
            for (;;) {
                UINT64 got = fence->GetCompletedValue();
                if (got == UINT64_MAX) {            /* device lost */
                    if (getenv("GPS_GFX_DEBUG"))
                        fprintf(stderr, "[gfx] fence reports device lost at frame %llu\n", frame);
                    out.device_lost = true;
                    break;
                }
                if (got >= want) break;
                SwitchToThread();
                if (qpc_now() - now > 5.0) {
                    if (getenv("GPS_GFX_DEBUG"))
                        fprintf(stderr, "[gfx] fence timeout at frame %llu (want %llu got %llu)\n",
                                frame, want, got);
                    out.device_lost = true;
                    break;
                }
            }
            if (out.device_lost) break;
        }
        else if (use_evq && frame >= (unsigned long long)INFLIGHT) {
            ID3D11Query *q = evq[(frame - INFLIGHT) % RING];
            if (q) {
                while (ctx->GetData(q, nullptr, 0, 0) == S_FALSE) SwitchToThread();
            }
        }

        /* constant buffer for this frame */
        CbData data;
        data.iters = (unsigned)iters;
        data.seed  = (unsigned)frame;
        data.a = (float)(frame & 255u) * 0.0039f;
        data.b = (float)((frame >> 3) & 255u) * 0.0039f;
        D3D11_MAPPED_SUBRESOURCE mres;
        if (FAILED(ctx->Map(cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mres))) {
            out.errmsg = "constant buffer update failed (device lost?)";
            out.device_lost = true;
            break;
        }
        memcpy(mres.pData, &data, sizeof data);
        ctx->Unmap(cb, 0);

        ctx->OMSetRenderTargets(1, &rtvHeavy, nullptr);
        ctx->RSSetViewports(1, &vpHeavy);
        ctx->PSSetShader(psHeavy, nullptr, 0);
        for (int p = 0; p < passes; ++p) ctx->Draw(3, 0);
        pixels += (double)W * (double)H * (double)passes;

        /* signature: rendered next to the load, read back, compared exactly */
        if (o.verify_every > 0 && rtvSig && sigStage &&
            (qpc_now() - lastVerify) >= (double)o.verify_every) {
            lastVerify = qpc_now();
            ctx->OMSetRenderTargets(1, &rtvSig, nullptr);
            ctx->RSSetViewports(1, &vpSig);
            ctx->PSSetShader(psSig, nullptr, 0);
            ctx->Draw(3, 0);
            ctx->CopyResource(sigStage, sigTex);

            D3D11_MAPPED_SUBRESOURCE ms;
            if (SUCCEEDED(ctx->Map(sigStage, 0, D3D11_MAP_READ, 0, &ms))) {
                long long bad = 0;
                const unsigned char *src = (const unsigned char *)ms.pData;
                for (int y = 0; y < SIG; ++y) {
                    const unsigned char *row = src + (size_t)y * ms.RowPitch;
                    for (int x = 0; x < SIG; ++x) {
                        unsigned h = sig_pixel((unsigned)x, (unsigned)y, (unsigned)frame);
                        if (row[x * 4 + 0] != (unsigned char)(h & 255u) ||
                            row[x * 4 + 1] != (unsigned char)((h >> 8) & 255u) ||
                            row[x * 4 + 2] != (unsigned char)((h >> 16) & 255u) ||
                            row[x * 4 + 3] != (unsigned char)((h >> 24) & 255u))
                            bad++;
                    }
                }
                ctx->Unmap(sigStage, 0);
                out.verify_runs++;
                out.verify_bad += bad;
            }
            ctx->OMSetRenderTargets(1, &rtvHeavy, nullptr);
            ctx->RSSetViewports(1, &vpHeavy);
            ctx->PSSetShader(psHeavy, nullptr, 0);
        }

        /* hand the frame to the kernel; Present also gives the driver the
         * back-pressure a hidden window would otherwise not provide */
        if (swap) {
            HRESULT pr = swap->Present(0, 0);
            if (getenv("GPS_GFX_DEBUG") && frame < 4)
                fprintf(stderr, "[gfx] present hr=0x%08lx frame=%llu\n",
                        (unsigned long)pr, frame);
            if (pr == DXGI_ERROR_DEVICE_REMOVED || pr == DXGI_ERROR_DEVICE_RESET) {
                out.device_lost = true;
                break;
            }
        } else if (use_evq) {
            ctx->End(evq[frame % RING]);
            ctx->Flush();
        } else {
            ctx->Flush();
        }

        if (fence && ctx4) {
            ++fenceValue;
            ctx4->Signal(fence, fenceValue);
            signalled[frame % RING] = fenceValue;
        }
        frame++;

        /* keep the window alive; a visible target must not look frozen */
        MSG msg;
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
            if (msg.message == WM_QUIT) { quit = true; break; }
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        if (quit) break;

        if (qpc_now() - lastTick >= 1.0) {
            lastTick = qpc_now();
            out.frames  = frame;
            out.elapsed = lastTick - t0;
            out.fps     = out.elapsed > 0 ? (double)frame / out.elapsed : 0;
            out.avg_ms  = frame > 1 ? sumMs / (double)(frame - 1) : 0;
            out.min_ms  = minMs < 1e8 ? minMs : 0;
            out.max_ms  = maxMs;
            out.gpix_s  = out.elapsed > 0 ? pixels / out.elapsed / 1e9 : 0;
            if (tick) tick(user, out);
        }
    }

    out.frames  = frame;
    out.elapsed = qpc_now() - t0;
    out.fps     = out.elapsed > 0 ? (double)frame / out.elapsed : 0;
    out.avg_ms  = frame > 1 ? sumMs / (double)(frame - 1) : 0;
    out.min_ms  = minMs < 1e8 ? minMs : 0;
    out.max_ms  = maxMs;
    out.gpix_s  = out.elapsed > 0 ? pixels / out.elapsed / 1e9 : 0;
    out.passes  = passes;
    out.iters   = iters;

    if (out.device_lost) {
        HRESULT why = dev->GetDeviceRemovedReason();
        char b[128];
        if (why == S_OK)
            snprintf(b, sizeof b, "the GPU stopped responding (no progress for 5 s)");
        else
            snprintf(b, sizeof b, "the graphics device was removed (0x%08lx)",
                     (unsigned long)why);
        out.errmsg = b;
    }
    out.ok = out.errmsg.empty() && frame > 0;

    for (int i = 0; i < RING; ++i) signalled[i] = 0;
    for (int i = 0; i < RING; ++i) if (evq[i]) evq[i]->Release();
    if (ctx4) ctx4->Release();
    if (fence) fence->Release();
    if (rstate) rstate->Release();
    if (cb) cb->Release();
    vs->Release(); psHeavy->Release(); psSig->Release();
    if (rtvSig) rtvSig->Release();
    if (sigTex) sigTex->Release();
    if (sigStage) sigStage->Release();
    rtvHeavy->Release();
    if (heavyTex) heavyTex->Release();
    if (swap) swap->Release();
    ctx->Release();
    dev->Release();
    if (hwnd) DestroyWindow(hwnd);
    return out.ok;
}

#else /* not Windows: the mode simply does not exist here */

bool gfx3d_available(std::string &why)
{
    why = "the 3D mode needs Direct3D 11, which only exists on Windows";
    return false;
}

bool gfx3d_run(const GfxOptions &, const std::atomic<bool> *, GfxTick, void *, GfxStats &out)
{
    out = GfxStats();
    out.errmsg = "the 3D mode needs Direct3D 11, which only exists on Windows";
    return false;
}

#endif /* _WIN32 */
