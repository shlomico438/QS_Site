# QuickScribe Windows helper

Citrix-safe medical overlay: record → upload/gaps/finalize → type into Clicks.

## Projects

| Project | Role |
|---|---|
| `QuickScribe.Typing` | Pure plan builder + Win32 `SendInput` sink |
| `QuickScribe.Typing.Tests` | Unit tests (no Citrix needed) |
| `QuickScribe.Typing.Harness` | Console tool to type into a focused field |
| `QuickScribe.Overlay` | WPF always-on-top helper (Phase 3) |

## Overlay (WPF) — compact Citrix dictation

Small always-on-top bar so most of the Citrix window stays visible. Collapsed by
default (Start / Stop only); expand ▾ for transcript preview and settings.

Run the commands below from this folder. In the private site checkout, that folder is `windows-helper`.

```powershell
dotnet run --project QuickScribe.Overlay
```

Flow: focus a Clicks/Notepad field → **הקלטה** → speak → **תמלול חי** types into
the focused field as you talk → **השהיה** types any remaining text. Falls back
to archive transcription (type on pause only) if live ASR is unavailable.
**Citrix / Clicks** is checked by default. Uncheck it for Notepad. The API address defaults to `https://www.getquickscribe.com/medical`.
Language defaults to **עברית** (settings → שפת תמלול). **התאמה רפואית** cleans
ASR/medical terms via the same API as the website, then Ctrl+A-replaces the
focused field. Esc aborts typing.

### Google login

Uses Supabase PKCE and a localhost callback. Add this exact redirect URL in
Supabase → Authentication → URL Configuration → Redirect URLs:

```
http://127.0.0.1:17864/oauth/callback
```

## Installer (for another PC)

Builds a self-contained Setup.exe (no .NET install required on the target PC):

```powershell
powershell -ExecutionPolicy Bypass -File installer/build.ps1
```

Output goes to `installer/dist/`:

- `QuickScribeMedicalHelper-Setup-0.1.0.exe` — double-click install (per-user, no admin)
- `QuickScribeMedicalHelper-Portable-0.1.0.zip` — unzip and run `QuickScribe.Overlay.exe`

Requires [Inno Setup](https://jrsoftware.org/isinfo.php) for the `.exe` installer (the script can install it via winget). The portable zip is always produced.

## Unit tests

```powershell
dotnet test
```

## Live test (Notepad or Clicks via Citrix)

1. Open Notepad (or a Clicks field in Citrix) and click into it.
2. From this folder:

```powershell
dotnet run --project QuickScribe.Typing.Harness -- --delay-ms 5000 --text "שלום amoxicillin"
```

3. Within 5 seconds, click into Notepad. Esc aborts.

Use `--text` so the shell cannot mangle the string. The harness prints UTF-16 codepoints before typing so you can confirm `amoxicillin` is really in the plan.

Useful flags:

- `--dry-run` — print the plan only
- `--citrix` — scancode mode for Clicks via Citrix
- `--he` / `--en` — assumed start layout (Citrix mode)
- `--ctrl-shift` — layout switch chord
- `--enter` — newlines as Enter
- `--delay-ms 5000` — countdown

## Notes

- **Local (default):** Hebrew via Unicode `SendInput`; English/digits via forced English VK — works with English tray.
- **Citrix (`--citrix`):** Hebrew scancodes + Alt+Shift/Ctrl+Shift.
- Digits, space, and hyphen are layout-neutral.
