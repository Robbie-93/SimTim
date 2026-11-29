"""
Automatisch bijwerken van een geïnstalleerde SimTim (PyInstaller-exe).

Een draaiende exe kan zichzelf op Windows niet overschrijven. Daarom:
  1. prepare_update(): release-zip uitpakken in een tijdelijke map, controleren
     en een plan maken (welke bestanden worden vervangen / blijven staan).
     Dit is de 'dry-run' die de gebruiker eerst te zien krijgt.
  2. launch_updater(): een klein batchbestand schrijven en starten. Dat wacht tot
     SimTim gesloten is, maakt een TIJDELIJKE back-up (in de tijdelijke updatemap),
     kopieert de nieuwe bestanden in de map van de exe (inclusief de map data) en
     start SimTim opnieuw. Mislukt het kopiëren, dan zet het de back-up terug en
     start de oude versie. Daarna wordt de back-up altijd verwijderd.

Nooit overschreven: config.json, simtim.log(*), update.log.
Bestanden die alleen lokaal in data staan (niet in de release) blijven staan.
"""

import logging
import os
import subprocess
import sys
import tempfile
import zipfile

updater_logger = logging.getLogger("updater")

# Bestanden/mappen in de installatiemap die een update nooit aanraakt
PROTECTED_FILES = ["config.json", "simtim.log", "simtim.log.*", "update.log"]
BACKUP_PREFIX = "backup_v"  # mappen uit een eerdere updater-versie: worden opgeruimd, nooit overschreven


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def install_dir():
    """Map waar de exe staat (en waar data/ en config.json naast staan)."""
    return os.path.dirname(sys.executable)


def _is_protected(rel_path):
    name = os.path.basename(rel_path).lower()
    if rel_path.lower().startswith(BACKUP_PREFIX):
        return True
    for pattern in PROTECTED_FILES:
        p = pattern.lower()
        if p.endswith(".*"):
            if name.startswith(p[:-1]):
                return True
        elif name == p:
            return True
    return False


def _find_release_root(extract_dir, current_exe_name):
    """Zoekt de map in de zip met de exe (de zip kan een extra bovenliggende map hebben)."""
    candidates = []
    for root, _dirs, files in os.walk(extract_dir):
        exes = [f for f in files if f.lower().endswith(".exe")]
        if exes:
            candidates.append((root, exes))
    if not candidates:
        return None, None

    # Ondiepste map met een exe; daarin bij voorkeur dezelfde naam als de huidige exe
    candidates.sort(key=lambda c: c[0].count(os.sep))
    root, exes = candidates[0]
    for preferred in (current_exe_name, "SimTim.exe"):
        for e in exes:
            if e.lower() == preferred.lower():
                return root, e
    return root, exes[0]


def prepare_update(zip_path, new_version):
    """
    Pakt de release uit en maakt een plan. Schrijft nog NIETS in de installatiemap.
    Retourneert een dict met o.a. 'replace' en 'keep' (lijsten met relatieve paden),
    of gooit een ValueError met een leesbare reden.
    """
    dst = install_dir()
    current_exe = os.path.basename(sys.executable)

    work_dir = tempfile.mkdtemp(prefix=f"SimTim_update_{new_version}_")
    extract_dir = os.path.join(work_dir, "extracted")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            bad = zf.testzip()
            if bad:
                raise ValueError(f"Corrupt file in update zip: {bad}")
            zf.extractall(extract_dir)
    except zipfile.BadZipFile as e:
        raise ValueError(f"Update zip could not be opened: {e}")

    src_root, new_exe = _find_release_root(extract_dir, current_exe)
    if not src_root:
        raise ValueError("No .exe found in the update zip")

    # Welke bestanden gaan er over de bestaande heen?
    replace, new_files = [], []
    for root, _dirs, files in os.walk(src_root):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), src_root)
            if _is_protected(rel):
                continue
            # De nieuwe exe komt onder de naam van de huidige exe te staan (snelkoppelingen blijven werken)
            target_rel = current_exe if rel == new_exe else rel
            if os.path.exists(os.path.join(dst, target_rel)):
                replace.append(target_rel)
            else:
                new_files.append(target_rel)

    # Wat blijft er staan? Beschermde bestanden + bestanden die alleen lokaal in data/ staan
    release_rel = set(replace) | set(new_files)
    keep = []
    for root, dirs, files in os.walk(dst):
        dirs[:] = [d for d in dirs if not d.lower().startswith(BACKUP_PREFIX)]
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), dst)
            if rel in release_rel:
                continue
            if _is_protected(rel) or rel.lower().startswith("data" + os.sep):
                keep.append(rel)

    plan = {
        "work_dir": work_dir,
        "src_root": src_root,
        "new_exe": new_exe,
        "current_exe": current_exe,
        "install_dir": dst,
        "new_version": new_version,
        "replace": sorted(replace),
        "new": sorted(new_files),
        "keep": sorted(keep),
    }
    updater_logger.info(
        f"Update {new_version} prepared: {len(replace)} file(s) to replace, "
        f"{len(new_files)} new, {len(keep)} kept (src={src_root})"
    )
    # Volledige lijsten in het log, zodat achteraf terug te zien is wat er gebeurd is
    updater_logger.info(f"Update replace: {', '.join(plan['replace']) or '-'}")
    updater_logger.info(f"Update new: {', '.join(plan['new']) or '-'}")
    updater_logger.info(f"Update keep: {', '.join(plan['keep']) or '-'}")
    return plan


def _pids_to_wait_for():
    """
    PID's die eerst moeten stoppen. Bij een PyInstaller one-file exe houdt het
    bootloader-proces (de ouder) de exe vast; bij one-dir is de ouder bv. Verkenner
    en wachten we daar NIET op.
    """
    pids = [os.getpid()]
    meipass = os.path.normcase(os.path.abspath(getattr(sys, "_MEIPASS", "")))
    if meipass and not meipass.startswith(os.path.normcase(install_dir())):
        pids.append(os.getppid())
    return pids


def _build_batch(plan, old_version):
    """Batchbestand dat de eigenlijke vervanging doet (draait nadat SimTim gesloten is)."""
    dst = plan["install_dir"]
    # Back-up in de tijdelijke updatemap: verdwijnt bij het opruimen, ook na een geslaagde update
    backup = os.path.join(plan["work_dir"], "backup")
    exclude_files = " ".join(f'"{p}"' for p in PROTECTED_FILES + [plan["new_exe"]])
    wait_lines = "\n".join(
        f':wait_{pid}\n'
        f'tasklist /FI "PID eq {pid}" 2>NUL | find "{pid}" >NUL\n'
        f'if not errorlevel 1 (\n'
        f'    set /a WAITED+=1\n'
        f'    if !WAITED! LSS 60 ( timeout /t 1 /nobreak >NUL & goto wait_{pid} )\n'
        f')'
        for pid in _pids_to_wait_for()
    )

    return f"""@echo off
chcp 65001 >NUL
setlocal EnableDelayedExpansion
rem Omgevingsvariabelen van de oude (PyInstaller) SimTim wissen, anders zoekt de
rem nieuwe exe zijn Python-DLL in de al verwijderde _MEI-map van de oude versie
set "_MEIPASS2="
set "_PYI_ARCHIVE_FILE="
set "_PYI_APPLICATION_HOME_DIR="
set "_PYI_PARENT_PROCESS_LEVEL="
set "_PYI_SPLASH_IPC="
set "PYINSTALLER_RESET_ENVIRONMENT=1"
rem SimTim updater - automatisch gegenereerd, verwijdert zichzelf na afloop
set "SRC={plan['src_root']}"
set "DST={dst}"
set "EXE={plan['current_exe']}"
set "NEWEXE={plan['new_exe']}"
set "BACKUP={backup}"
set "WORK={plan['work_dir']}"
set "LOG={os.path.join(dst, 'update.log')}"
set WAITED=0

echo [%date% %time%] Update to {plan['new_version']} started, waiting for SimTim to close >> "%LOG%"
{wait_lines}

rem --- Tijdelijke back-up van de huidige versie (alleen voor terugzetten bij een fout) ---
rem Oude backup_v*-mappen van een eerdere updater-versie opruimen
for /d %%D in ("%DST%\\{BACKUP_PREFIX}*") do rmdir /s /q "%%~fD"
robocopy "%DST%" "%BACKUP%" "%EXE%" /R:5 /W:2 /NJH /NJS /NP >NUL
if errorlevel 8 goto backup_failed
if exist "%DST%\\data" robocopy "%DST%\\data" "%BACKUP%\\data" /E /R:5 /W:2 /NJH /NJS /NP >NUL
if errorlevel 8 goto backup_failed
echo [%date% %time%] Temporary backup written >> "%LOG%"

rem --- Nieuwe exe onder de huidige naam (opnieuw proberen: OneDrive/virusscanner kan hem even vasthouden) ---
set TRIES=0
:copy_exe
copy /Y "%SRC%\\%NEWEXE%" "%DST%\\%EXE%" >NUL 2>&1
if errorlevel 1 (
    set /a TRIES+=1
    if !TRIES! LSS 15 ( timeout /t 2 /nobreak >NUL & goto copy_exe )
    goto restore
)

rem --- Overige bestanden incl. data\\ (lokale extra bestanden blijven staan) ---
robocopy "%SRC%" "%DST%" /E /XF {exclude_files} /XD "{BACKUP_PREFIX}*" /R:5 /W:2 /NJH /NJS /NP >> "%LOG%"
if errorlevel 8 goto restore

echo [%date% %time%] Update to {plan['new_version']} installed >> "%LOG%"
start "" "%DST%\\%EXE%"
goto cleanup

:backup_failed
echo [%date% %time%] ERROR: backup failed, update aborted, starting current version >> "%LOG%"
start "" "%DST%\\%EXE%"
goto cleanup

:restore
echo [%date% %time%] ERROR: copying failed, restoring previous version >> "%LOG%"
robocopy "%BACKUP%" "%DST%" /E /R:5 /W:2 /NJH /NJS /NP >> "%LOG%"
start "" "%DST%\\%EXE%"

:cleanup
rem Tijdelijke map (uitgepakte release + back-up) en dit bestand verwijderen
(goto) 2>NUL & rmdir /s /q "%WORK%" >NUL 2>&1 & del "%~f0"
"""


def _clean_environment():
    """
    Omgeving zonder de variabelen die de PyInstaller-bootloader van DEZE SimTim zette.
    Zonder dit denkt de nieuw gestarte exe dat hij een kindproces is en zoekt hij zijn
    Python-DLL in de _MEI-map van de oude versie ("Failed to load Python DLL").
    """
    env = dict(os.environ)
    meipass = getattr(sys, "_MEIPASS", None)
    for key in list(env):
        upper = key.upper()
        if upper.startswith("_MEI") or upper.startswith("_PYI"):
            env.pop(key, None)
        elif meipass and upper in ("TCL_LIBRARY", "TK_LIBRARY", "TCLLIBPATH") \
                and os.path.normcase(env[key]).startswith(os.path.normcase(meipass)):
            env.pop(key, None)
    # PATH kan ook naar de oude _MEI-map wijzen: die delen eruit halen
    if meipass and "PATH" in env:
        parts = [p for p in env["PATH"].split(os.pathsep)
                 if not os.path.normcase(p).startswith(os.path.normcase(meipass))]
        env["PATH"] = os.pathsep.join(parts)
    # PyInstaller >= 6.9: behandel de volgende start als een nieuw, zelfstandig proces
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def launch_updater(plan, old_version):
    """Schrijft het batchbestand en start het los van SimTim. SimTim moet daarna afsluiten."""
    bat_path = os.path.join(tempfile.gettempdir(), f"simtim_update_{plan['new_version']}.bat")
    with open(bat_path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(_build_batch(plan, old_version))

    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(["cmd", "/c", bat_path], creationflags=flags, close_fds=True, env=_clean_environment())
    updater_logger.info(f"Updater started ({bat_path}); SimTim will now close and restart as {plan['new_version']}")
    return bat_path
