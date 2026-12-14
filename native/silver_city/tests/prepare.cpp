#include "../tools/prepare.hpp"
#include <cstdio>
using namespace startup;
namespace {
int count=0;
void verify(bool pass) {
    ++count;
    if (!pass) throw std::runtime_error("startup fixture failed");
}
template<class Fn>
bool refused(Fn fn) {
    try {fn();}
    catch (const std::runtime_error&) {return true;}
    return false;
}
}
int main() {
    try {
        verify(enable("[Other]\nx=1")=="[Other]\nx=1\n[ConsoleVariables]\nAccessibility.Enable=1\n");
        std::string bom="\xef\xbb\xbf[ConsoleVariables]\r\n";
        verify(enable(bom+"x=22\r\n")==bom+"Accessibility.Enable=1\r\nx=22\r\n");
        verify(enable("[ConsoleVariables]")=="[ConsoleVariables]\nAccessibility.Enable=1\n");
        std::string enabled="[consolevariables]\nAccessibility.Enable = TRUE\n";
        verify(enable(enabled)==enabled);
        verify(refused([] {enable("[ConsoleVariables]\nAccessibility.Enable=0\n");}));
        verify(refused([] {enable(std::string(10,'\0'));}));
        verify(refused([] {enable("[ConsoleVariables]\n[ConsoleVariables]\n");}));
        auto dir=fs::temp_directory_path()/(L"asp-test-"+std::to_wstring(GetCurrentProcessId())+
                                            L"-"+std::to_wstring(GetTickCount64()));
        verify(fs::create_directory(dir));
        Config config(dir/"Engine.ini");
        const std::string original="; fixture\r\n[General]\r\nx=11\r\n";
        File(config.ini,true,true).write(original);
        verify(config.prepare());
        verify(File(config.backup,false).read()==original);
        verify(File(config.ini,false).read()==enable(original));
        verify(refused([&] {Config(config.ini).prepare();}));
        config.restore();
        verify(File(config.ini,false).read()==original && !fs::exists(config.backup));
        verify(config.prepare());
        File(config.ini,true).write("external");
        verify(refused([&] {config.restore();}));
        verify(File(config.ini,false).read()=="external" && File(config.backup,false).read()==original);
        File(config.ini,true).write(original);
        config.restore();
        verify(!fs::exists(config.backup));
        fs::remove(config.ini);
        fs::remove(dir);
        std::printf("%d config checks passed\n",count);
        return 0;
    } catch (const std::exception& e) {std::fprintf(stderr,"%s after %d\n",e.what(),count); return 1;}
}
