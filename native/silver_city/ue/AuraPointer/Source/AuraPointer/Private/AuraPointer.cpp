// Project-side module. Requires a game build that explicitly enables this plugin.
#include "CoreMinimal.h"
#include "Containers/Ticker.h"
#include "Engine/Engine.h"
#include "Engine/GameViewportClient.h"
#include "Framework/Application/SlateApplication.h"
#include "Framework/Application/SlateUser.h"
#include "GenericPlatform/GenericWindow.h"
#include "HAL/PlatformProcess.h"
#include "Input/Events.h"
#include "Input/HittestGrid.h"
#include "InputCoreTypes.h"
#include "Layout/Visibility.h"
#include "Layout/WidgetPath.h"
#include "Misc/CommandLine.h"
#include "Misc/Parse.h"
#include "Modules/ModuleManager.h"
#include "Widgets/SWindow.h"
#include "AuraPointerPolicy.h"

DEFINE_LOG_CATEGORY_STATIC(LogAuraPointer, Log, All);

class FAuraPointerModule final : public IModuleInterface
{
    // Reserve a virtual user for this integration. Do not share it with any
    // WidgetInteractionComponent in the same project.
    static constexpr int32 VirtualUser = 7;
    static constexpr uint32 PointerIndex = 1;
    FTSTicker::FDelegateHandle Ticker;
    TWeakPtr<SWindow> Target;
    TSharedPtr<FSlateVirtualUserHandle> Handle;
    AspPointerHost* Host = nullptr;
    void* BoundHwnd = nullptr;
    bool bDispatching = false;
    bool bOwnGesture = false;
    bool bTrace = false;

    static TSharedPtr<SWindow> GetGameWindow()
    {
        if (!FSlateApplication::IsInitialized() || !GEngine || !GEngine->GameViewport)
        {
            return nullptr;
        }
        return GEngine->GameViewport->GetWindow();
    }

    TSharedPtr<FSlateUser> VirtualSlateUser() const
    {
        if (!Handle || !FSlateApplication::IsInitialized()) return nullptr;
        TSharedPtr<FSlateUser> User = FSlateApplication::Get().GetUser(Handle->GetUserIndex());
        return User && User->IsVirtualUser() ? User : nullptr;
    }

    void Cancel()
    {
        if (!bOwnGesture) return;
        bOwnGesture = false;
        if (TSharedPtr<FSlateUser> User = VirtualSlateUser())
        {
            if (User->GetDragDropContent().IsValid()) User->CancelDragDrop();
            if (User->HasCapture(PointerIndex)) User->ReleaseCapture(PointerIndex);
        }
    }

    static bool IsSlider(const FName Name)
    {
        return Name == TEXT("SSlider") || Name == TEXT("SSPSlider");
    }

    static uint32 Classify(const FWidgetPath& Path)
    {
        uint32 Bits = ASP_HIT_PATH;
        for (int32 I = 0; I < Path.Widgets.Num(); ++I)
        {
            const FName Type = Path.Widgets[I].Widget->GetType();
            if (Type == TEXT("SButton") || Type == TEXT("SSPButton")) Bits |= ASP_HIT_BUTTON;
            if (Type == TEXT("SCheckBox")) Bits |= ASP_HIT_CHECKBOX;
            if (IsSlider(Type)) Bits |= ASP_HIT_SLIDER;
            if (Type == TEXT("SViewport")) Bits |= ASP_HIT_VIEWPORT;
        }
        return Bits;
    }

    static FVector2D Desktop(const FSlateRect& Rect, int32 X, int32 Y, uint32 W, uint32 H)
    {
        return FVector2D(AuraPointerPolicy::PixelCenter(X, W, Rect.Left, Rect.Right),
                         AuraPointerPolicy::PixelCenter(Y, H, Rect.Top, Rect.Bottom));
    }

    uint32 Inspect(int32 X, int32 Y, uint32 W, uint32 H, FWidgetPath& OutPath, FSlateRect& Rect) const
    {
        TSharedPtr<SWindow> Window = Target.Pin();
        TSharedPtr<FSlateUser> User = VirtualSlateUser();
        if (!Window || Window != GetGameWindow() || !User || !W || !H ||
            !Window->GetNativeWindow() || Window->GetNativeWindow()->GetOSWindowHandle() != BoundHwnd)
            return ASP_HIT_BLOCKED;
        TSharedPtr<SWindow> Modal = FSlateApplication::Get().GetActiveModalWindow();
        if (Modal && Modal != Window) return ASP_HIT_BLOCKED;
        Rect = Window->GetClientRectInScreen();
        if (Rect.Right <= Rect.Left || Rect.Bottom <= Rect.Top) return ASP_HIT_BLOCKED;
        uint32 Bits = 0;
        if (User->HasCapture(PointerIndex)) Bits |= ASP_HIT_CAPTURED;
        if (User->IsDragDropping()) Bits |= ASP_HIT_DRAGGING;
        auto Widgets = Window->GetHittestGrid().GetBubblePath(Desktop(Rect, X, Y, W, H),
                                                            0.0f, false, Handle->GetUserIndex());
        if (Widgets.IsEmpty()) return Bits;
        OutPath = FWidgetPath(Widgets);
        if (!OutPath.IsValid() || OutPath.GetWindow() != Window.ToSharedRef()) return ASP_HIT_BLOCKED;
        return Bits | Classify(OutPath);
    }

    static uint32_t OnHit(int32_t X, int32_t Y, uint32_t W, uint32_t H, void* Context)
    {
        auto* Self = static_cast<FAuraPointerModule*>(Context);
        if (!IsInGameThread() || Self->bDispatching) return ASP_HIT_BLOCKED;
        TGuardValue<bool> Guard(Self->bDispatching, true);
        FWidgetPath Path;
        FSlateRect Rect;
        return Self->Inspect(X, Y, W, H, Path, Rect);
    }

    bool Route(const AspPointerEvent& E)
    {
        if (!IsInGameThread() || bDispatching) return false;
        TGuardValue<bool> Guard(bDispatching, true);
        if (E.kind == ASP_MOUSE_CANCEL)
        {
            Cancel();
            return true;
        }
        FWidgetPath Path;
        FSlateRect Rect;
        const uint32 Hit = Inspect(E.x, E.y, E.width, E.height, Path, Rect);
        TSharedPtr<FSlateUser> User = VirtualSlateUser();
        if (!User || (Hit & ASP_HIT_BLOCKED)) return false;
        FSlateApplication& App = FSlateApplication::Get();
        const auto Captor = User->GetPointerCaptor(PointerIndex);
        const auto Choice = AuraPointerPolicy::Choose(E.kind, E.left_down != 0, bOwnGesture,
            User->IsVirtualUser(), Hit, Captor && IsSlider(Captor->GetType()));
        if (Choice == AuraPointerPolicy::PathChoice::Reject) return false;
        if (Choice == AuraPointerPolicy::PathChoice::CapturedSlider)
        {
            App.GeneratePathToWidgetUnchecked(Captor.ToSharedRef(), Path, EVisibility::Visible);
            const auto Window = Target.Pin();
            if (!Window || !Path.IsValid() || Path.GetWindow() != Window.ToSharedRef() ||
                Path.GetLastWidget() != Captor.ToSharedRef()) return false;
        }
        const FVector2D Position = Desktop(Rect, E.x, E.y, E.width, E.height);
        const int32 UserIndex = Handle->GetUserIndex();
        TSet<FKey> Pressed;
        if (E.left_down) Pressed.Add(EKeys::LeftMouseButton);
        const FKey Effect = E.kind == ASP_MOUSE_MOVE ? EKeys::Invalid : EKeys::LeftMouseButton;
        FPointerEvent Pointer(static_cast<uint32>(UserIndex), PointerIndex, Position,
                              Desktop(Rect, E.previous_x, E.previous_y, E.width, E.height), Pressed, Effect, 0.f,
                              FModifierKeysState());
        // Only the virtual user's reserved pointer is updated. The read-only
        // Inspect path never calls SetPointerPosition or routes mouse events.
        User->SetPointerPosition(PointerIndex, Position);
        bool bAccepted = false;
        bool bHandled = false;
        switch (E.kind)
        {
        case ASP_MOUSE_MOVE:
            // Some widgets only consume the down/up. Moves still establish hover.
            bHandled = App.RoutePointerMoveEvent(Path, Pointer, false);
            bAccepted = true;
            break;
        case ASP_MOUSE_DOWN:
            bOwnGesture = true;
            bHandled = App.RoutePointerDownEvent(Path, Pointer).IsEventHandled();
            bAccepted = bHandled;
            break;
        case ASP_MOUSE_UP:
            bHandled = App.RoutePointerUpEvent(Path, Pointer).IsEventHandled();
            bAccepted = bHandled;
            Cancel();
            break;
        default:
            return false;
        }
        if (bTrace)
        {
            UE_LOG(LogAuraPointer, Log, TEXT("kind=%u xy=%d,%d pathFlags=%u depth=%d handled=%d accepted=%d captureAfter=%d"),
                E.kind, E.x, E.y, Hit, Path.Widgets.Num(), bHandled, bAccepted, User->HasCapture(PointerIndex));
        }
        return bAccepted;
    }

    static int32_t OnPointer(const AspPointerEvent* Event, void* Context)
    {
        return static_cast<FAuraPointerModule*>(Context)->Route(*Event) ? 1 : 0;
    }

    void Unbind()
    {
        if (Host && asp_pointer_host_close(Host) != ASP_OK) return;
        Host = nullptr;
        BoundHwnd = nullptr;
        Cancel();
        Handle.Reset();
        Target.Reset();
    }

    bool Tick(float)
    {
        if (!IsInGameThread() || bDispatching) return true;
        auto Window = GetGameWindow();
        void* Hwnd = Window && Window->GetNativeWindow() ? Window->GetNativeWindow()->GetOSWindowHandle() : nullptr;
        if (Host && (!Window || Window != Target.Pin() || Hwnd != BoundHwnd)) Unbind();
        if (Host || !Hwnd) return true;
        const AspStatus Result = asp_pointer_host_open(ASP_ABI, reinterpret_cast<uint64>(Hwnd),
                                                       &OnPointer, this, &Host);
        if (Result != ASP_OK)
        {
            UE_LOG(LogAuraPointer, Error, TEXT("Pointer registration failed (%d)"), Result);
            return false;
        }
        Target = Window;
        BoundHwnd = Hwnd;
        Handle = FSlateApplication::Get().FindOrCreateVirtualUser(VirtualUser);
        if (!VirtualSlateUser())
        {
            UE_LOG(LogAuraPointer, Error, TEXT("Virtual user slot %d unavailable"), VirtualUser);
            Unbind();
            return false;
        }
        const AspStatus HitResult = asp_pointer_host_set_hit_handler(Host, &OnHit);
        if (HitResult != ASP_OK)
        {
            UE_LOG(LogAuraPointer, Error, TEXT("Hit test registration failed (%d)"), HitResult);
            Unbind();
            return false;
        }
        // Publish the actual viewport identity only after both callbacks are live.
        UE_LOG(LogAuraPointer, Display, TEXT("ready pid=%u hwnd=%llu abi=%u slot=%d pointer=%u"),
            FPlatformProcess::GetCurrentProcessId(), reinterpret_cast<uint64>(BoundHwnd),
            ASP_ABI, VirtualUser, PointerIndex);
        return true;
    }

public:
    void StartupModule() override
    {
        if (IsRunningCommandlet() || IsRunningDedicatedServer() ||
            !FParse::Param(FCommandLine::Get(), TEXT("AuraPointer"))) return;
        UE_LOG(LogAuraPointer, Display, TEXT("Module started, awaiting game viewport"));
        bTrace = FParse::Param(FCommandLine::Get(), TEXT("AuraPointerTrace"));
        Ticker = FTSTicker::GetCoreTicker().AddTicker(
            FTickerDelegate::CreateRaw(this, &FAuraPointerModule::Tick), 0.25f);
    }

    void ShutdownModule() override
    {
        if (Ticker.IsValid()) FTSTicker::GetCoreTicker().RemoveTicker(Ticker);
        Unbind();
    }
};

IMPLEMENT_MODULE(FAuraPointerModule, AuraPointer)
