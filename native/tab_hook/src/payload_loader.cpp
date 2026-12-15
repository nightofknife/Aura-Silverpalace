#include "payload_loader.hpp"

#include <algorithm>
#include <cstring>
#include <string>
#include <vector>

namespace {

constexpr size_t kMaxPayloadBytes = 64u * 1024u * 1024u;

std::string Number(DWORD value) {
  return std::to_string(static_cast<unsigned long>(value));
}

bool ReadWholeFile(const std::wstring& path, std::vector<uint8_t>* bytes,
                   std::string* detail) {
  const HANDLE file = CreateFileW(path.c_str(), GENERIC_READ,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                  nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
  if (file == INVALID_HANDLE_VALUE) {
    *detail = "open failed (win32=" + Number(GetLastError()) + ")";
    return false;
  }
  LARGE_INTEGER size{};
  if (!GetFileSizeEx(file, &size) || size.QuadPart <= 0 ||
      static_cast<uint64_t>(size.QuadPart) > kMaxPayloadBytes) {
    *detail = "file size is invalid or exceeds 64 MiB";
    CloseHandle(file);
    return false;
  }
  bytes->assign(static_cast<size_t>(size.QuadPart), 0);
  size_t offset = 0;
  while (offset < bytes->size()) {
    DWORD read = 0;
    const DWORD chunk = static_cast<DWORD>(
        std::min<size_t>(bytes->size() - offset, 1024u * 1024u));
    if (!ReadFile(file, bytes->data() + offset, chunk, &read, nullptr) || read == 0) {
      *detail = "read failed (win32=" + Number(GetLastError()) + ")";
      CloseHandle(file);
      return false;
    }
    offset += read;
  }
  CloseHandle(file);
  return true;
}

bool RangeFits(size_t offset, size_t length, size_t limit) {
  return offset <= limit && length <= limit - offset;
}

bool ApplyRelocations(uint8_t* image, size_t image_size, uintptr_t delta,
                      const IMAGE_DATA_DIRECTORY& directory, std::string* detail) {
  if (delta == 0) return true;
  if (directory.VirtualAddress == 0 || directory.Size == 0) {
    *detail = "image has no relocation directory";
    return false;
  }
  if (!RangeFits(directory.VirtualAddress, directory.Size, image_size)) {
    *detail = "relocation directory is outside the image";
    return false;
  }
  size_t offset = 0;
  while (offset < directory.Size) {
    if (!RangeFits(directory.VirtualAddress + offset, sizeof(IMAGE_BASE_RELOCATION),
                   image_size)) {
      *detail = "relocation block header is truncated";
      return false;
    }
    const auto* block = reinterpret_cast<const IMAGE_BASE_RELOCATION*>(
        image + directory.VirtualAddress + offset);
    if (block->SizeOfBlock < sizeof(IMAGE_BASE_RELOCATION) ||
        !RangeFits(directory.VirtualAddress + offset, block->SizeOfBlock, image_size)) {
      *detail = "relocation block is malformed";
      return false;
    }
    const size_t count = (block->SizeOfBlock - sizeof(IMAGE_BASE_RELOCATION)) / sizeof(WORD);
    const auto* entries = reinterpret_cast<const WORD*>(block + 1);
    for (size_t i = 0; i < count; ++i) {
      const WORD entry = entries[i];
      const WORD type = static_cast<WORD>(entry >> 12);
      const WORD low = static_cast<WORD>(entry & 0x0FFF);
      if (type == IMAGE_REL_BASED_ABSOLUTE) continue;
      const size_t target_rva = static_cast<size_t>(block->VirtualAddress) + low;
      if (type == IMAGE_REL_BASED_DIR64) {
        if (!RangeFits(target_rva, sizeof(uint64_t), image_size)) {
          *detail = "DIR64 relocation points outside the image";
          return false;
        }
        auto* target = reinterpret_cast<uint64_t*>(image + target_rva);
        *target += delta;
      } else if (type == IMAGE_REL_BASED_HIGHLOW) {
        if (!RangeFits(target_rva, sizeof(uint32_t), image_size)) {
          *detail = "HIGHLOW relocation points outside the image";
          return false;
        }
        auto* target = reinterpret_cast<uint32_t*>(image + target_rva);
        *target += static_cast<uint32_t>(delta);
      } else {
        *detail = "unsupported relocation type " + std::to_string(type);
        return false;
      }
    }
    offset += block->SizeOfBlock;
  }
  return true;
}

bool ResolveImports(uint8_t* image, size_t image_size,
                    const IMAGE_DATA_DIRECTORY& directory, std::string* detail) {
  if (directory.VirtualAddress == 0 || directory.Size == 0) return true;
  if (!RangeFits(directory.VirtualAddress, directory.Size, image_size)) {
    *detail = "import directory is outside the image";
    return false;
  }
  auto* descriptor = reinterpret_cast<IMAGE_IMPORT_DESCRIPTOR*>(
      image + directory.VirtualAddress);
  for (;; ++descriptor) {
    const auto* raw = reinterpret_cast<const uint8_t*>(descriptor);
    if (!RangeFits(static_cast<size_t>(raw - image), sizeof(*descriptor), image_size)) {
      *detail = "import descriptor is truncated";
      return false;
    }
    if (descriptor->Name == 0 && descriptor->FirstThunk == 0 &&
        descriptor->OriginalFirstThunk == 0) {
      break;
    }
    const size_t name_rva = descriptor->Name;
    if (name_rva == 0 || name_rva >= image_size ||
        image[name_rva] == '\0') {
      *detail = "import DLL name is invalid";
      return false;
    }
    const char* dll_name = reinterpret_cast<const char*>(image + name_rva);
    HMODULE dll = GetModuleHandleA(dll_name);
    if (!dll) dll = LoadLibraryA(dll_name);
    if (!dll) {
      *detail = std::string("could not load dependency '") + dll_name + "' (win32=" +
                Number(GetLastError()) + ")";
      return false;
    }
    const size_t lookup_rva = descriptor->OriginalFirstThunk
                                  ? descriptor->OriginalFirstThunk
                                  : descriptor->FirstThunk;
    if (lookup_rva == 0 || descriptor->FirstThunk == 0) {
      *detail = "import thunk table is invalid";
      return false;
    }
    for (size_t index = 0;; ++index) {
      const size_t lookup_offset = lookup_rva + index * sizeof(ULONG_PTR);
      const size_t thunk_offset = descriptor->FirstThunk + index * sizeof(ULONG_PTR);
      if (!RangeFits(lookup_offset, sizeof(ULONG_PTR), image_size) ||
          !RangeFits(thunk_offset, sizeof(ULONG_PTR), image_size)) {
        *detail = "import thunk is outside the image";
        return false;
      }
      const ULONG_PTR thunk = *reinterpret_cast<const ULONG_PTR*>(image + lookup_offset);
      if (thunk == 0) break;
      FARPROC proc = nullptr;
      if (thunk & IMAGE_ORDINAL_FLAG64) {
        proc = GetProcAddress(dll, reinterpret_cast<LPCSTR>(thunk & 0xFFFFu));
      } else {
        if (thunk >= image_size ||
            !RangeFits(static_cast<size_t>(thunk), sizeof(IMAGE_IMPORT_BY_NAME), image_size)) {
          *detail = "import name points outside the image";
          return false;
        }
        const auto* by_name = reinterpret_cast<const IMAGE_IMPORT_BY_NAME*>(
            image + static_cast<size_t>(thunk));
        proc = GetProcAddress(dll, reinterpret_cast<LPCSTR>(by_name->Name));
      }
      if (!proc) {
        *detail = std::string("missing import from '") + dll_name + "'";
        return false;
      }
      *reinterpret_cast<ULONG_PTR*>(image + thunk_offset) =
          reinterpret_cast<ULONG_PTR>(proc);
    }
  }
  return true;
}

bool ProtectSections(uint8_t* image, size_t image_size,
                     const IMAGE_NT_HEADERS64& nt, std::string* detail) {
  const IMAGE_SECTION_HEADER* section = IMAGE_FIRST_SECTION(&nt);
  for (WORD i = 0; i < nt.FileHeader.NumberOfSections; ++i, ++section) {
    if (section->Misc.VirtualSize == 0) continue;
    if (!RangeFits(section->VirtualAddress, section->Misc.VirtualSize, image_size)) {
      *detail = "section lies outside the mapped image";
      return false;
    }
    DWORD protection = PAGE_READONLY;
    const DWORD flags = section->Characteristics;
    if (flags & IMAGE_SCN_MEM_EXECUTE) {
      protection = (flags & IMAGE_SCN_MEM_WRITE) ? PAGE_EXECUTE_READWRITE
                                                 : PAGE_EXECUTE_READ;
    } else if (flags & IMAGE_SCN_MEM_WRITE) {
      protection = PAGE_READWRITE;
    }
    DWORD ignored = 0;
    if (!VirtualProtect(image + section->VirtualAddress,
                        section->Misc.VirtualSize, protection, &ignored)) {
      *detail = "could not protect section " + std::to_string(i) + " (win32=" +
                Number(GetLastError()) + ")";
      return false;
    }
  }
  return true;
}

void* FindManualExport(uintptr_t base, const char* name) {
  if (!base || !name) return nullptr;
  const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
  if (dos->e_magic != IMAGE_DOS_SIGNATURE) return nullptr;
  const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
  if (nt->Signature != IMAGE_NT_SIGNATURE || nt->OptionalHeader.Magic != IMAGE_NT_OPTIONAL_HDR64_MAGIC) {
    return nullptr;
  }
  const auto& export_dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXPORT];
  if (export_dir.VirtualAddress == 0 || export_dir.Size == 0) return nullptr;
  const auto* exports = reinterpret_cast<const IMAGE_EXPORT_DIRECTORY*>(
      base + export_dir.VirtualAddress);
  const auto* names = reinterpret_cast<const DWORD*>(base + exports->AddressOfNames);
  const auto* ordinals = reinterpret_cast<const WORD*>(base + exports->AddressOfNameOrdinals);
  const auto* functions = reinterpret_cast<const DWORD*>(base + exports->AddressOfFunctions);
  for (DWORD i = 0; i < exports->NumberOfNames; ++i) {
    const auto* candidate = reinterpret_cast<const char*>(base + names[i]);
    if (std::strcmp(candidate, name) != 0) continue;
    const WORD ordinal = ordinals[i];
    if (ordinal >= exports->NumberOfFunctions) return nullptr;
    const DWORD rva = functions[ordinal];
    // Forwarded exports are not used by the payload contract.
    if (rva >= export_dir.VirtualAddress &&
        rva < export_dir.VirtualAddress + export_dir.Size) {
      return nullptr;
    }
    return reinterpret_cast<void*>(base + rva);
  }
  return nullptr;
}

bool ResolveExports(LoadedPayloadModule* module, std::string* detail) {
  auto lookup = [module](const char* name) -> void* {
    if (!module->manual) return reinterpret_cast<void*>(GetProcAddress(module->module, name));
    return FindManualExport(module->base, name);
  };
  module->abi_version = reinterpret_cast<AuraPayloadAbiVersionFn>(
      lookup(AURA_PAYLOAD_EXPORT_ABI));
  module->init = reinterpret_cast<AuraPayloadInitFn>(lookup(AURA_PAYLOAD_EXPORT_INIT));
  module->handle = reinterpret_cast<AuraPayloadHandleFn>(
      lookup(AURA_PAYLOAD_EXPORT_HANDLE));
  module->free_response = reinterpret_cast<AuraPayloadFreeResponseFn>(
      lookup(AURA_PAYLOAD_EXPORT_FREE));
  if (!module->abi_version || !module->init || !module->handle || !module->free_response) {
    *detail = "payload is missing one of the ABI exports";
    return false;
  }
  return true;
}

bool PrepareStaticTls(uint8_t* image, size_t image_size,
                      const IMAGE_NT_HEADERS64& nt, std::string* detail) {
  const auto& directory = nt.OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_TLS];
  if (directory.VirtualAddress == 0 || directory.Size == 0) return true;
  if (!RangeFits(directory.VirtualAddress, directory.Size, image_size)) {
    *detail = "TLS directory is outside the image";
    return false;
  }
  const auto* tls = reinterpret_cast<const IMAGE_TLS_DIRECTORY64*>(
      image + directory.VirtualAddress);
  const uintptr_t base = reinterpret_cast<uintptr_t>(image);
  auto in_image = [base, image_size](uintptr_t address, size_t size) {
    return address >= base && address - base <= image_size &&
           size <= image_size - (address - base);
  };
  if (tls->EndAddressOfRawData < tls->StartAddressOfRawData ||
      (tls->EndAddressOfRawData - tls->StartAddressOfRawData) > kMaxPayloadBytes) {
    *detail = "TLS raw data range is invalid";
    return false;
  }
  const DWORD tls_index = TlsAlloc();
  if (tls_index == TLS_OUT_OF_INDEXES) {
    *detail = "TlsAlloc failed (win32=" + Number(GetLastError()) + ")";
    return false;
  }
  if (tls->AddressOfIndex) {
    if (!in_image(tls->AddressOfIndex, sizeof(DWORD))) {
      TlsFree(tls_index);
      *detail = "TLS index address is outside the image";
      return false;
    }
    *reinterpret_cast<DWORD*>(tls->AddressOfIndex) = tls_index;
  }
  const size_t raw_size = static_cast<size_t>(
      tls->EndAddressOfRawData - tls->StartAddressOfRawData);
  const size_t block_size = raw_size + static_cast<size_t>(tls->SizeOfZeroFill);
  void* block = nullptr;
  if (block_size != 0) {
    block = HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, block_size);
    if (!block) {
      TlsFree(tls_index);
      *detail = "could not allocate the initial TLS block";
      return false;
    }
    if (raw_size != 0) {
      if (!in_image(tls->StartAddressOfRawData, raw_size) ||
          !in_image(tls->EndAddressOfRawData, 0)) {
        HeapFree(GetProcessHeap(), 0, block);
        TlsFree(tls_index);
        *detail = "TLS raw data is outside the image";
        return false;
      }
      std::memcpy(block, reinterpret_cast<const void*>(tls->StartAddressOfRawData), raw_size);
    }
  }
  if (!TlsSetValue(tls_index, block)) {
    if (block) HeapFree(GetProcessHeap(), 0, block);
    TlsFree(tls_index);
    *detail = "TlsSetValue failed (win32=" + Number(GetLastError()) + ")";
    return false;
  }
  if (tls->AddressOfCallBacks) {
    if (!in_image(tls->AddressOfCallBacks, sizeof(uintptr_t))) {
      *detail = "TLS callback table is outside the image";
      return false;
    }
    using TlsCallbackFn = void (NTAPI*)(PVOID, DWORD, PVOID);
    auto* callbacks = reinterpret_cast<uintptr_t*>(tls->AddressOfCallBacks);
    for (size_t i = 0; i < 64 && callbacks[i] != 0; ++i) {
      if (!in_image(callbacks[i], 1)) {
        *detail = "TLS callback address is outside the image";
        return false;
      }
      reinterpret_cast<TlsCallbackFn>(callbacks[i])(image, DLL_PROCESS_ATTACH, nullptr);
    }
  }
  return true;
}

bool ManualMapPayload(const std::wstring& path, LoadedPayloadModule* out,
                      std::string* detail) {
  std::vector<uint8_t> file;
  if (!ReadWholeFile(path, &file, detail)) return false;
  if (file.size() < sizeof(IMAGE_DOS_HEADER)) {
    *detail = "file is smaller than a DOS header";
    return false;
  }
  const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(file.data());
  if (dos->e_magic != IMAGE_DOS_SIGNATURE || dos->e_lfanew < 0 ||
      static_cast<size_t>(dos->e_lfanew) + sizeof(IMAGE_NT_HEADERS64) > file.size()) {
    *detail = "file is not a PE64 image";
    return false;
  }
  const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(file.data() + dos->e_lfanew);
  if (nt->Signature != IMAGE_NT_SIGNATURE ||
      nt->OptionalHeader.Magic != IMAGE_NT_OPTIONAL_HDR64_MAGIC ||
      nt->FileHeader.Machine != IMAGE_FILE_MACHINE_AMD64 ||
      nt->OptionalHeader.SizeOfImage == 0) {
    *detail = "file is not a Windows x64 PE image";
    return false;
  }
  const size_t image_size = nt->OptionalHeader.SizeOfImage;
  if (image_size > kMaxPayloadBytes || nt->OptionalHeader.SizeOfHeaders > image_size ||
      nt->OptionalHeader.SizeOfHeaders > file.size()) {
    *detail = "PE header sizes are invalid";
    return false;
  }
  uint8_t* image = static_cast<uint8_t*>(VirtualAlloc(
      nullptr, image_size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
  if (!image) {
    *detail = "VirtualAlloc failed (win32=" + Number(GetLastError()) + ")";
    return false;
  }
  std::memcpy(image, file.data(), nt->OptionalHeader.SizeOfHeaders);
  const IMAGE_SECTION_HEADER* section = IMAGE_FIRST_SECTION(nt);
  for (WORD i = 0; i < nt->FileHeader.NumberOfSections; ++i, ++section) {
    if (section->SizeOfRawData == 0) continue;
    if (!RangeFits(section->PointerToRawData, section->SizeOfRawData, file.size()) ||
        !RangeFits(section->VirtualAddress, section->SizeOfRawData, image_size)) {
      VirtualFree(image, 0, MEM_RELEASE);
      *detail = "section raw data is outside the file or image";
      return false;
    }
    std::memcpy(image + section->VirtualAddress,
                file.data() + section->PointerToRawData, section->SizeOfRawData);
  }
  const uintptr_t delta = reinterpret_cast<uintptr_t>(image) -
                          static_cast<uintptr_t>(nt->OptionalHeader.ImageBase);
  if (!ApplyRelocations(image, image_size, delta,
                        nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_BASERELOC],
                        detail)) {
    VirtualFree(image, 0, MEM_RELEASE);
    return false;
  }
  if (!ResolveImports(image, image_size,
                      nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT],
                      detail)) {
    VirtualFree(image, 0, MEM_RELEASE);
    return false;
  }
  if (!ProtectSections(image, image_size, *nt, detail)) {
    VirtualFree(image, 0, MEM_RELEASE);
    return false;
  }
  DWORD ignored = 0;
  VirtualProtect(image, nt->OptionalHeader.SizeOfHeaders, PAGE_READONLY, &ignored);

  // Register unwind metadata for C++/SEH code in the private mapping. Some
  // images contain no exception directory (for example tiny payloads).
  const auto& exception_dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXCEPTION];
  if (exception_dir.VirtualAddress != 0 && exception_dir.Size >= sizeof(RUNTIME_FUNCTION)) {
    using RtlAddFunctionTableFn = BOOLEAN (NTAPI*)(PRUNTIME_FUNCTION, DWORD, DWORD64);
    const auto add_table = reinterpret_cast<RtlAddFunctionTableFn>(
        GetProcAddress(GetModuleHandleW(L"ntdll.dll"), "RtlAddFunctionTable"));
    if (add_table && RangeFits(exception_dir.VirtualAddress, exception_dir.Size, image_size)) {
      add_table(reinterpret_cast<PRUNTIME_FUNCTION>(image + exception_dir.VirtualAddress),
                exception_dir.Size / sizeof(RUNTIME_FUNCTION),
                reinterpret_cast<DWORD64>(image));
    }
  }

  if (!FindManualExport(reinterpret_cast<uintptr_t>(image), AURA_PAYLOAD_EXPORT_ABI) ||
      !FindManualExport(reinterpret_cast<uintptr_t>(image), AURA_PAYLOAD_EXPORT_INIT) ||
      !FindManualExport(reinterpret_cast<uintptr_t>(image), AURA_PAYLOAD_EXPORT_HANDLE) ||
      !FindManualExport(reinterpret_cast<uintptr_t>(image), AURA_PAYLOAD_EXPORT_FREE)) {
    VirtualFree(image, 0, MEM_RELEASE);
    *detail = "image does not export the payload ABI";
    return false;
  }
  if (!PrepareStaticTls(image, image_size, *nt, detail)) {
    return false;
  }

  bool entry_ok = true;
  if (nt->OptionalHeader.AddressOfEntryPoint != 0) {
    if (nt->OptionalHeader.AddressOfEntryPoint >= image_size) {
      VirtualFree(image, 0, MEM_RELEASE);
      *detail = "entry point lies outside the image";
      return false;
    }
    using EntryPointFn = BOOL (WINAPI*)(HINSTANCE, DWORD, LPVOID);
    const auto entry = reinterpret_cast<EntryPointFn>(
        image + nt->OptionalHeader.AddressOfEntryPoint);
    entry_ok = entry(reinterpret_cast<HINSTANCE>(image), DLL_PROCESS_ATTACH, nullptr) != FALSE;
  }
  out->module = nullptr;
  out->base = reinterpret_cast<uintptr_t>(image);
  out->manual = true;
  out->loader = "manual";
  out->path = path;
  if (!entry_ok) {
    *detail = "payload DllMain returned FALSE";
    return false;
  }
  if (!ResolveExports(out, detail)) {
    *detail = "mapped payload failed: " + *detail;
    return false;
  }
  return true;
}

bool LoadWithWindowsLoader(const std::wstring& path, LoadedPayloadModule* out,
                           std::string* error_code, std::string* detail) {
  const HMODULE module = LoadLibraryW(path.c_str());
  if (!module) {
    *error_code = "payload_load_failed";
    *detail = "LoadLibraryW failed (win32=" + Number(GetLastError()) + ")";
    return false;
  }
  out->module = module;
  out->base = reinterpret_cast<uintptr_t>(module);
  out->manual = false;
  out->loader = "loadlibrary";
  out->path = path;
  if (!ResolveExports(out, detail)) {
    FreeLibrary(module);
    *out = LoadedPayloadModule{};
    // The Windows loader accepted the file. A missing ABI export is a payload
    // contract error, not a reason to map the same image a second time.
    *error_code = "payload_exports_missing";
    return false;
  }
  return true;
}

}  // namespace

std::wstring Utf8ToWide(const std::string& text) {
  if (text.empty()) return {};
  const int needed = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(),
                                         static_cast<int>(text.size()), nullptr, 0);
  if (needed <= 0) return {};
  std::wstring wide(static_cast<size_t>(needed), L'\0');
  MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(),
                      static_cast<int>(text.size()), wide.data(), needed);
  return wide;
}

std::string WideToUtf8(const std::wstring& text) {
  if (text.empty()) return {};
  const int needed = WideCharToMultiByte(CP_UTF8, 0, text.data(),
                                         static_cast<int>(text.size()), nullptr, 0,
                                         nullptr, nullptr);
  if (needed <= 0) return {};
  std::string utf8(static_cast<size_t>(needed), '\0');
  WideCharToMultiByte(CP_UTF8, 0, text.data(), static_cast<int>(text.size()),
                      utf8.data(), needed, nullptr, nullptr);
  return utf8;
}

bool LoadPayloadModule(const std::wstring& path, const std::string& loader_mode,
                       LoadedPayloadModule* out, std::string* error_code,
                       std::string* error_detail) {
  if (!out) return false;
  *out = LoadedPayloadModule{};
  if (path.empty()) {
    *error_code = "payload_path_missing";
    *error_detail = "payload path is empty";
    return false;
  }
  std::string detail;
  const std::string mode = loader_mode.empty() ? "auto" : loader_mode;
  if (mode == "loadlibrary" || mode == "auto") {
    std::string load_code;
    if (LoadWithWindowsLoader(path, out, &load_code, &detail)) {
      return true;
    }
    if (load_code == "payload_exports_missing" || mode == "loadlibrary") {
      *error_code = load_code;
      *error_detail = detail;
      return false;
    }
  }
  std::string manual_detail;
  if (ManualMapPayload(path, out, &manual_detail)) {
    return true;
  }
  *error_code = "payload_manual_map_failed";
  *error_detail = mode == "manual" ? manual_detail : detail + "; manual fallback: " + manual_detail;
  return false;
}

void UnloadFailedPayloadModule(LoadedPayloadModule* module) {
  if (!module) return;
  if (module->module && !module->manual) FreeLibrary(module->module);
  // A manually mapped image that may have run its entry point stays mapped.
  // Non-active failed maps are tiny and rare; keeping them avoids executing
  // cleanup code against partially initialized runtime state.
  *module = LoadedPayloadModule{};
}
