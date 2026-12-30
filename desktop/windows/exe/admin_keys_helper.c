/* ADHDPlayerKeys.exe: hands the two player keys to keys.py while a program started as administrator is active
   (docs/adr/0008). Windows keeps the keyboard away from ordinary programs then, and keys.py is one.

   This is the only part of the player that keeps running as administrator, so it has to be readable in one sitting.
   It has no network, no files and no arguments, and it is plain C without a runtime library: a .NET or Python
   program loads whatever library the listener's environment variables name, and any ordinary program can set those.

   It sends keys.py only
     - the presses and releases of the two player keys, and only when these type nothing (Ctrl, F-keys, ...), so
       another program that names its window "ADHDPlayerKeys" cannot use this one to read what is typed;
     - "another key went down", without saying which, and only while a player key is held: that makes Ctrl+C a
       shortcut and not a tap.
   It says nothing while keys.py hears the keyboard itself, and ends 30 s after keys.py has gone.

   Built by build.py. A change here needs a higher AdminKeys.Version, so that the tray menu offers the new helper. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

static const wchar_t KEYS_CLASS[] = L"ADHDPlayerKeys";                 /* the window of keys.py */
static const wchar_t TITLE[] = L"ADHD Player keys helper";             /* keys.py looks for it to see whether this runs */
static UINT handed_over;
static ULONGLONG keys_seen;

static BOOL types_nothing(int vk)
{
    return (vk >= 0x10 && vk <= 0x14)      /* Shift, Ctrl, Alt, Pause, Caps Lock */
        || (vk >= 0x21 && vk <= 0x2D)      /* Page Up ... Insert */
        || (vk >= 0x5B && vk <= 0x5F)      /* Windows, Menu, Sleep */
        || (vk >= 0x70 && vk <= 0x87)      /* F1 ... F24 */
        || (vk >= 0x90 && vk <= 0x91)      /* Num Lock, Scroll Lock */
        || (vk >= 0xA0 && vk <= 0xB7);     /* left and right Shift, Ctrl, Alt; browser, volume and media keys */
}

/* A key keys.py listens to, as it wrote it on its own window; 0 for a key that types something. */
static int player_key(HWND keys, const wchar_t *name)
{
    int vk = (int)(INT_PTR)GetPropW(keys, name);
    return types_nothing(vk) ? vk : 0;
}

/* As keys.py `sided`: Raw Input reports Ctrl, Alt and Shift without their side. */
static int sided(const RAWKEYBOARD *key)
{
    if (key->VKey == VK_CONTROL) return key->Flags & RI_KEY_E0 ? VK_RCONTROL : VK_LCONTROL;
    if (key->VKey == VK_MENU) return key->Flags & RI_KEY_E0 ? VK_RMENU : VK_LMENU;
    if (key->VKey == VK_SHIFT) return key->MakeCode == 0x36 ? VK_RSHIFT : VK_LSHIFT;
    return key->VKey;
}

/* The integrity level of the program that owns a window; the highest when Windows does not tell. */
static DWORD integrity(HWND window)
{
    DWORD pid = 0, size = 0, level = MAXDWORD;
    HANDLE process, token;
    union { TOKEN_MANDATORY_LABEL label; BYTE room[128]; } data;
    GetWindowThreadProcessId(window, &pid);
    process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!process) return level;
    if (OpenProcessToken(process, TOKEN_QUERY, &token)) {
        if (GetTokenInformation(token, TokenIntegrityLevel, &data, sizeof data, &size))
            level = *GetSidSubAuthority(data.label.Label.Sid, (DWORD)(*GetSidSubAuthorityCount(data.label.Label.Sid) - 1));
        CloseHandle(token);
    }
    CloseHandle(process);
    return level;
}

static BOOL held(int vk) { return vk && (GetAsyncKeyState(vk) & 0x8000); }

static void input(HRAWINPUT handle)
{
    RAWINPUT raw;
    UINT size = sizeof raw;
    HWND keys, active;
    int vk, volume, skip;
    BOOL up, player;
    if (GetRawInputData(handle, RID_INPUT, &raw, &size, sizeof(RAWINPUTHEADER)) == (UINT)-1) return;
    if (raw.header.dwType != RIM_TYPEKEYBOARD || raw.data.keyboard.VKey >= 0xFF) return;
    keys = FindWindowW(KEYS_CLASS, NULL);
    if (!keys) return;
    vk = sided(&raw.data.keyboard);
    up = (raw.data.keyboard.Flags & RI_KEY_BREAK) != 0;
    volume = player_key(keys, L"ADHDPlayerVolumeKey");
    skip = player_key(keys, L"ADHDPlayerSkipKey");
    player = vk == volume || vk == skip;
    if (!player && (up || !(held(volume) || held(skip)))) return;
    /* Windows gives a program no keys while a window of a higher integrity level is active. */
    active = GetForegroundWindow();
    if (!active || integrity(active) <= integrity(keys)) return;
    PostMessageW(keys, handed_over, (WPARAM)(player ? vk : 0), (LPARAM)up);
}

static LRESULT CALLBACK window_proc(HWND window, UINT message, WPARAM w, LPARAM l)
{
    if (message == WM_INPUT) input((HRAWINPUT)l);
    else if (message == WM_TIMER) {
        if (FindWindowW(KEYS_CLASS, NULL)) keys_seen = GetTickCount64();
        else if (GetTickCount64() - keys_seen > 30000) ExitProcess(0);
    }
    return DefWindowProcW(window, message, w, l);
}

void start(void)
{
    static WNDCLASSW type;                 /* static: zeroed without a runtime library */
    static MSG message;
    RAWINPUTDEVICE keyboard;
    HWND window;
    handed_over = RegisterWindowMessageW(L"ADHDPlayerKeyEvent");
    keys_seen = GetTickCount64();
    type.lpfnWndProc = window_proc;
    type.hInstance = GetModuleHandleW(NULL);
    type.lpszClassName = L"ADHDPlayerKeysHelper";
    RegisterClassW(&type);
    window = CreateWindowExW(0, type.lpszClassName, TITLE, 0, 0, 0, 0, 0, NULL, NULL, type.hInstance, NULL);
    keyboard.usUsagePage = 1;
    keyboard.usUsage = 6;
    keyboard.dwFlags = RIDEV_INPUTSINK;
    keyboard.hwndTarget = window;
    if (!window || !RegisterRawInputDevices(&keyboard, 1, sizeof keyboard)) ExitProcess(2);
    SetTimer(window, 1, 5000, NULL);
    while (GetMessageW(&message, NULL, 0, 0) > 0) DispatchMessageW(&message);
    ExitProcess(0);
}
