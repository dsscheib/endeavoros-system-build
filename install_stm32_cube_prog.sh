#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

main() {
  [[ $# -le 1 ]] || die "Usage: $0 [archive.zip]"
  st_preflight
  local archive payload icon=applications-development
  local target="$HOME/STMicroelectronics/STM32Cube/STM32CubeProgrammer"
  local wrapper="$HOME/.local/bin/stm32cubeprogrammer"
  local cli_wrapper="$HOME/.local/bin/STM32_Programmer_CLI"
  local desktop="$HOME/.local/share/applications/st-com-stm32cubeprogrammer.desktop"
  archive=$(find_archive "${1:-}" 'SetupSTM32CubeProgrammer_*.zip' 'SetupSTM32CubeProgrammer-*.zip')
  verify_installer "$archive"
  if install_is_current "$target" "$wrapper" "$cli_wrapper" "$desktop"; then
    log_info "STM32CubeProgrammer is already installed from this archive at $target (unchanged)."
    return 0
  fi
  if stop_if_check_only STM32CubeProgrammer "$archive"; then return 0; fi
  start_workspace cubeprogrammer
  archive=$(stage_installer "$archive")
  python3 "$SCRIPT_DIR/scripts/st_assets.py" zip "$archive" "$WORK_DIR/archive"
  # The supplied Linux launcher loads the adjacent .exe, which is an IzPack JAR.
  # Invoke Java directly so paths are quoted and its failure status is preserved.
  payload=$(unique_file "$WORK_DIR/archive" 'SetupSTM32CubeProgrammer-*.exe')
  check_executable "$WORK_DIR/archive/jre/bin/java"
  begin_install "$target"
  python3 "$SCRIPT_DIR/scripts/st_assets.py" response "$SCRIPT_DIR/resources/izpack/cubeprogrammer.xml" "$INSTALL_DIR" "$WORK_DIR/response.xml" "$payload"
  # ST's post-install also appends an STM32_PRG_PATH export for this versioned
  # directory to ~/.bashrc. The dotfiles already export it through the stable
  # symlink, and an edited ~/.bashrc stops 'chezmoi apply', so put it back.
  local bashrc="$HOME/.bashrc" saved_bashrc="$WORK_DIR/bashrc" status=0
  if [[ -e $bashrc ]]; then cp -p -- "$bashrc" "$saved_bashrc"; fi
  # ST's post-install script copies ./jre into bin/jre. Preserve its expected
  # working directory without requiring a display for unattended setup.
  (
    cd -- "$(dirname "$payload")"
    "$WORK_DIR/archive/jre/bin/java" -Djava.awt.headless=true -jar "$payload" "$WORK_DIR/response.xml"
  ) || status=$?
  if [[ -e $saved_bashrc ]]; then cp -p -- "$saved_bashrc" "$bashrc"; else rm -f -- "$bashrc"; fi
  ((status == 0)) || return "$status"
  check_executable "$INSTALL_DIR/bin/STM32_Programmer_CLI"
  check_executable "$INSTALL_DIR/bin/STM32CubeProgrammerLauncher"
  check_executable "$INSTALL_DIR/bin/jre/bin/java"
  check_elf_dependencies "$INSTALL_DIR/bin/STM32_Programmer_CLI"
  if convert_icon_to_png "$INSTALL_DIR/util/Programmer.ico" "$INSTALL_DIR/launcher.png"; then icon="$INSTALL_DIR/launcher.png"; fi
  # GUI and CLI both execute from bin so their relative library paths work.
  # Match the actual X11 class reported by CubeProgrammer's main window.
  st_finish STM32CubeProgrammer "$wrapper" "$INSTALL_DIR/bin/STM32CubeProgrammerLauncher" "$INSTALL_DIR/bin" "$icon" com.st.app.Main "$desktop"
  write_wrapper "$cli_wrapper" "$INSTALL_DIR/bin" "$INSTALL_DIR/bin/STM32_Programmer_CLI"
  if [[ -x "$INSTALL_DIR/bin/STM32TrustedPackageCreator_CLI" ]]; then
    write_wrapper "$HOME/.local/bin/STM32TrustedPackageCreator_CLI" "$INSTALL_DIR/bin" "$INSTALL_DIR/bin/STM32TrustedPackageCreator_CLI"
  fi
  log_info "STM32CubeProgrammer GUI and CLI installed at $INSTALL_TARGET; previous versions are retained."
}
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
