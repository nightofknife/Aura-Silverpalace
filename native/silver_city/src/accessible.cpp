#include "internal.hpp"
#include <oleacc.h>
#include <UIAutomation.h>
#include <wrl/client.h>
#include <string_view>

namespace asp {
namespace {
using Microsoft::WRL::ComPtr;
struct Text {
    BSTR value = nullptr;
    ~Text() { SysFreeString(value); }
    bool is(std::wstring_view s) const { return value && std::wstring_view(value,SysStringLen(value))==s; }
};
struct Variant {
    VARIANT value{};
    ~Variant() { VariantClear(&value); }
};
struct Client {
    ComPtr<IUIAutomation> automation;
    ComPtr<IUIAutomationElement> root;
    ComPtr<IAccessible> accessible;
    explicit Client(const Binding& game) {
        checked(CoCreateInstance(CLSID_CUIAutomation,nullptr,CLSCTX_INPROC_SERVER,
                                  IID_PPV_ARGS(&automation)),ASP_NO_PROVIDER);
        checked(automation->ElementFromHandle(game.window,&root),ASP_NO_PROVIDER);
        require(root!=nullptr,ASP_NO_PROVIDER);
        int pid=0;
        Text framework,cls;
        checked(root->get_CurrentProcessId(&pid),ASP_NO_PROVIDER);
        require(static_cast<DWORD>(pid)==game.pid,ASP_TARGET_LOST);
        checked(root->get_CurrentFrameworkId(&framework.value),ASP_NO_PROVIDER);
        checked(root->get_CurrentClassName(&cls.value),ASP_NO_PROVIDER);
        require(framework.is(L"Slate") && cls.is(L"SWindow"),ASP_NO_PROVIDER);
        checked(AccessibleObjectFromWindow(game.window,static_cast<DWORD>(OBJID_CLIENT),
                                            IID_PPV_ARGS(&accessible)),ASP_NO_PROVIDER);
        require(accessible!=nullptr,ASP_NO_PROVIDER);
    }
};

AspRect location(IAccessible* control,VARIANT child,RECT client,int32_t x,int32_t y) {
    Variant state;
    checked(control->get_accState(child,&state.value),ASP_UNSAFE_BUTTON);
    constexpr long unavailable=STATE_SYSTEM_UNAVAILABLE|STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN;
    require(state.value.vt==VT_I4 && !(state.value.lVal&unavailable),ASP_UNSAFE_BUTTON);
    LONG l=0,t=0,w=0,h=0;
    checked(control->accLocation(&l,&t,&w,&h,child),ASP_UNSAFE_BUTTON);
    require(l>=client.left && l<client.right && t>=client.top && t<client.bottom,ASP_UNSAFE_BUTTON);
    AspRect box{l-client.left,t-client.top,w,h};
    require(safe_button(box,client,x,y),ASP_UNSAFE_BUTTON);
    return box;
}
bool same(const AspRect& a,const AspRect& b) {
    return a.x==b.x && a.y==b.y && a.width==b.width && a.height==b.height;
}
}

AspRect button(const Operation& op,int32_t x,int32_t y,const AspRect* expected,
               AspReceipt* receipt,AspSession* login_guard) {
    require(x>=0 && x<op.client.right-op.client.left && y>=0 && y<op.client.bottom-op.client.top,
            ASP_INVALID_ARGUMENT);
    Client client(op.target);
    ComPtr<IAccessible> control;
    VARIANT child{};
    child.vt=VT_I4;
    // Never walk descendants or hit-test the desktop. Poll only this point
    // while Slate initializes its provider. Invocations are never retried.
    for (auto delay:{0ms,150ms,350ms,500ms,650ms,750ms,900ms}) {
        op.wait(delay);
        Variant hit;
        checked(client.accessible->accHitTest(op.client.left+x,op.client.top+y,&hit.value),ASP_NO_BUTTON);
        if (hit.value.vt==VT_I4 && hit.value.lVal>0) {
            control=client.accessible;
            child.lVal=hit.value.lVal;
            break;
        }
        if (hit.value.vt==VT_DISPATCH && hit.value.pdispVal) {
            checked(hit.value.pdispVal->QueryInterface(IID_PPV_ARGS(&control)),ASP_NO_BUTTON);
            ComPtr<IUnknown> root_id,control_id;
            checked(client.accessible.As(&root_id),ASP_NO_BUTTON);
            checked(control.As(&control_id),ASP_NO_BUTTON);
            require(root_id.Get()!=control_id.Get(),ASP_UNSAFE_BUTTON);
            child.lVal=CHILDID_SELF;
            break;
        }
    }
    require(control!=nullptr,ASP_NO_BUTTON);
    Variant role;
    Text action;
    checked(control->get_accRole(child,&role.value),ASP_NO_BUTTON);
    require(role.value.vt==VT_I4 && role.value.lVal==ROLE_SYSTEM_PUSHBUTTON,ASP_NO_BUTTON);
    checked(control->get_accDefaultAction(child,&action.value),ASP_NO_BUTTON);
    require(SysStringLen(action.value)>0,ASP_NO_BUTTON);
    const auto box=location(control.Get(),child,op.client,x,y);
    op.wait(0ms);
    if (!receipt) return box;
    if (login_guard) {
        require(box.width==48 && box.height==48 &&
                std::abs(box.x+24-x)<=2 && std::abs(box.y+24-y)<=2,ASP_UNSAFE_BUTTON);
        const auto fresh=login_guard->next(op,Clock::now()+1200ms);
        require(fresh.page==ASP_PAGE_LOGIN,ASP_WRONG_PAGE);
        receipt->before_frame=fresh.id;
    } else {
        require(expected && same(*expected,box),ASP_UNSAFE_BUTTON);
    }
    require(same(box,location(control.Get(),child,op.client,x,y)),ASP_UNSAFE_BUTTON);
    op.wait(0ms);
    receipt->flags|=ASP_SENT;
    require(control->accDoDefaultAction(child)==S_OK,ASP_RESULT_UNKNOWN);
    return box;
}
}
