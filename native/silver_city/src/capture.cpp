#include "internal.hpp"
#include <d3d11.h>
#include <dwmapi.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>

namespace asp {
namespace {
using namespace winrt::Windows::Graphics;
using namespace winrt::Windows::Graphics::Capture;
using winrt::com_ptr;

uint64_t now_us() {
    LARGE_INTEGER counter{},freq{};
    QueryPerformanceCounter(&counter);
    QueryPerformanceFrequency(&freq);
    return (counter.QuadPart/freq.QuadPart)*1000000ULL +
        (counter.QuadPart%freq.QuadPart)*1000000ULL/freq.QuadPart;
}

class Wgc final : public Camera {
    com_ptr<ID3D11Device> d3d;
    com_ptr<ID3D11DeviceContext> ctx;
    com_ptr<ID3D11Texture2D> staging;
    GraphicsCaptureItem item{nullptr};
    Direct3D11CaptureFramePool pool{nullptr};
    GraphicsCaptureSession session{nullptr};
    SizeInt32 size{};
    UINT width=0,height=0;
    std::shared_ptr<Handle> ready;
    winrt::event_token token{};

    void copy(Direct3D11CaptureFrame const& frame, const Operation& op, Frame& out) {
        const UINT w=op.client.right-op.client.left, h=op.client.bottom-op.client.top;
        const auto current=frame.ContentSize();
        require(current.Width==size.Width && current.Height==size.Height,ASP_WINDOW_CHANGED);
        RECT bounds=op.client;
        auto matches=[&] {return bounds.right-bounds.left==current.Width &&
                                  bounds.bottom-bounds.top==current.Height;};
        if (!matches()) {
            if (FAILED(DwmGetWindowAttribute(op.target.window,DWMWA_EXTENDED_FRAME_BOUNDS,
                                             &bounds,sizeof(bounds))) || !matches())
                require(GetWindowRect(op.target.window,&bounds) && matches(),ASP_WINDOW_CHANGED);
        }
        require(bounds.left<=op.client.left && bounds.top<=op.client.top &&
                bounds.right>=op.client.right && bounds.bottom>=op.client.bottom,ASP_WINDOW_CHANGED);
        const UINT x=op.client.left-bounds.left,y=op.client.top-bounds.top;
        auto access=frame.Surface().as<::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess>();
        com_ptr<ID3D11Texture2D> surface;
        checked(access->GetInterface(__uuidof(ID3D11Texture2D),surface.put_void()),ASP_CAPTURE_FAILED);
        D3D11_TEXTURE2D_DESC desc{};
        surface->GetDesc(&desc);
        require(desc.Width>=x+w && desc.Height>=y+h && desc.Format==DXGI_FORMAT_B8G8R8A8_UNORM,
                ASP_CAPTURE_FAILED);
        if (!staging || width!=w || height!=h) {
            D3D11_TEXTURE2D_DESC cpu{};
            cpu.Width=w; cpu.Height=h; cpu.MipLevels=cpu.ArraySize=cpu.SampleDesc.Count=1;
            cpu.Format=desc.Format; cpu.Usage=D3D11_USAGE_STAGING; cpu.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
            staging=nullptr;
            checked(d3d->CreateTexture2D(&cpu,nullptr,staging.put()),ASP_CAPTURE_FAILED);
            width=w; height=h;
        }
        D3D11_BOX src{x,y,0,x+w,y+h,1};
        ctx->CopySubresourceRegion(staging.get(),0,0,0,0,surface.get(),0,&src);
        out.pixels.resize(size_t{w}*h*4);
        D3D11_MAPPED_SUBRESOURCE pixels{};
        checked(ctx->Map(staging.get(),0,D3D11_MAP_READ,0,&pixels),ASP_CAPTURE_FAILED);
        for (UINT row=0;row<h;row++) {
            memcpy(out.pixels.data()+size_t{row}*w*4,
                   static_cast<const BYTE*>(pixels.pData)+size_t{row}*pixels.RowPitch,w*4);
        }
        ctx->Unmap(staging.get(),0);
        op.check();
        out.info.width=w; out.info.height=h; out.info.stride=w*4;
        out.info.page=identify(out.pixels.data(),w,h,w*4);
    }
public:
    void start(HWND hwnd) {
        require(GraphicsCaptureSession::IsSupported(),ASP_CAPTURE_FAILED);
        auto factory=winrt::get_activation_factory<GraphicsCaptureItem,IGraphicsCaptureItemInterop>();
        checked(factory->CreateForWindow(hwnd,winrt::guid_of<GraphicsCaptureItem>(),winrt::put_abi(item)),
                ASP_CAPTURE_FAILED);
        size=item.Size();
        require(size.Width>0 && size.Height>0,ASP_CAPTURE_FAILED);
        checked(D3D11CreateDevice(nullptr,D3D_DRIVER_TYPE_HARDWARE,nullptr,D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                     nullptr,0,D3D11_SDK_VERSION,d3d.put(),nullptr,ctx.put()),ASP_CAPTURE_FAILED);
        auto dxgi=d3d.as<IDXGIDevice>();
        winrt::com_ptr<::IInspectable> wrapped;
        checked(CreateDirect3D11DeviceFromDXGIDevice(dxgi.get(),wrapped.put()),ASP_CAPTURE_FAILED);
        auto device=wrapped.as<winrt::Windows::Graphics::DirectX::Direct3D11::IDirect3DDevice>();
        pool=Direct3D11CaptureFramePool::CreateFreeThreaded(device,
              winrt::Windows::Graphics::DirectX::DirectXPixelFormat::B8G8R8A8UIntNormalized,2,size);
        ready=std::make_shared<Handle>(CreateEventW(nullptr,FALSE,FALSE,nullptr));
        require(ready->value!=nullptr,ASP_CAPTURE_FAILED);
        // Callback owns only the event, never a session or a caller's pixel buffer.
        token=pool.FrameArrived([signal=ready](auto const&,auto const&) noexcept {SetEvent(signal->value);});
        session=pool.CreateCaptureSession(item);
        session.IsCursorCaptureEnabled(false);
        session.StartCapture();
    }
    void next(const Operation& op,Clock::time_point deadline,Frame& out) override {
        const auto since=now_us();
        for (;;) {
            op.check();
            require(Clock::now()<deadline,ASP_TIMEOUT);
            auto frame=pool.TryGetNextFrame();
            if (!frame) {
                require(WaitForSingleObject(ready->value,10)!=WAIT_FAILED,ASP_CAPTURE_FAILED);
                continue;
            }
            const auto stamp=static_cast<uint64_t>(frame.SystemRelativeTime().count()/10);
            // Reject old frames queued while the game was covered, resized or minimized.
            if (stamp>=since && stamp>out.info.time_us) {
                copy(frame,op,out);
                frame.Close();
                require(Clock::now()<=deadline,ASP_TIMEOUT);
                out.info.time_us=stamp;
                ++out.info.id;
                return;
            }
            frame.Close();
        }
    }
    ~Wgc() override {
        if (pool && token.value) pool.FrameArrived(token);
        try { if (session) session.Close(); } catch (...) {}
        try { if (pool) pool.Close(); } catch (...) {}
    }
};
}
std::unique_ptr<Camera> make_camera(HWND hwnd) {
    auto camera=std::make_unique<Wgc>();
    camera->start(hwnd);
    return camera;
}
}
