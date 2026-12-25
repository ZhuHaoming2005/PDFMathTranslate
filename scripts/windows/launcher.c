// GUI subsystem entry point for the bundled runtime. No shell or file associations.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

#ifdef STOP_SERVER
#define ACTION L" stop"
#else
#define ACTION L""
#endif

int WINAPI WinMain(HINSTANCE instance, HINSTANCE previous, LPSTR args, int show) {
    static wchar_t folder[32768], python[32768], command[32768];
    DWORD size = GetModuleFileNameW(NULL, folder, ARRAYSIZE(folder));
    if (!size || size >= ARRAYSIZE(folder)) return 1;
    wchar_t *slash = wcsrchr(folder, L'\\');
    if (!slash) return 1;
    *slash = L'\0';

    int n = swprintf(python, ARRAYSIZE(python), L"%ls\\runtime\\pythonw.exe", folder);
    if (n < 0 || n >= (int)ARRAYSIZE(python)) return 1;
    n = swprintf(command, ARRAYSIZE(command), L"\"%ls\" \"%ls\\runtime\\launcher.pyw\"%ls",
                 python, folder, ACTION);
    if (n < 0 || n >= (int)ARRAYSIZE(command)) return 1;

    STARTUPINFOW start = {0};
    PROCESS_INFORMATION process = {0};
    start.cb = sizeof(start);
    if (!CreateProcessW(python, command, NULL, NULL, FALSE, 0, NULL, folder, &start, &process)) {
        MessageBoxW(NULL, L"Could not start the bundled Python runtime. Extract the complete ZIP.",
                    L"pdfTrans", MB_OK | MB_ICONERROR);
        return 1;
    }
    CloseHandle(process.hThread);
    DWORD result = 1;
    if (WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &result);
    CloseHandle(process.hProcess);
    return (int)result;
}
