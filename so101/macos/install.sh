#!/bin/bash
set -euo pipefail
if [[ "$(id -u)" == 0 ]]; then
    printf 'Ошибка: установщик запущен от root.\n' >&2
    exit 1
fi
base="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"
if [[ "$(uname -s)" != Darwin ]]; then
    printf 'Ошибка: установщик предназначен для macOS.\n' >&2
    exit 1
fi
if ! command -v docker >/dev/null && [[ ! -x /Applications/Docker.app/Contents/Resources/bin/docker ]]; then
    printf 'Ошибка: не найден Docker Desktop.\n' >&2
    exit 1
fi
missing=()
for tool in uv ffmpeg; do
    if ! command -v "$tool" >/dev/null; then
        missing+=("$tool")
    fi
done
if [[ -n "${missing[*]-}" ]]; then
    if ! command -v brew >/dev/null; then
        printf 'Установка Homebrew...\n'
        brew_installer="$(mktemp -t so101-homebrew)"
        trap 'rm -f "$brew_installer"' EXIT
        curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh -o "$brew_installer"
        /bin/bash "$brew_installer"
        hash -r
        if ! command -v brew >/dev/null; then
            printf 'Ошибка: Homebrew не установлен.\n' >&2
            exit 1
        fi
    fi
    printf 'Установка зависимостей...\n'
    brew install "${missing[@]}"
fi
target="$HOME/.local/bin/so101"
mkdir -p "$(dirname "$target")"
if [[ -e "$target" && ! -L "$target" ]]; then
    printf 'Ошибка: уже существует файл %s.\n' "$target" >&2
    exit 1
fi
chmod u+x "$base/so101"
ln -sfn "$base/so101" "$target"
bash_login="$HOME/.bash_profile"
for candidate in "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.profile"; do
    if [[ -f "$candidate" ]]; then
        bash_login="$candidate"
        break
    fi
done
for rc in "$HOME/.zshrc" "$HOME/.bashrc" "$bash_login"; do
    line='case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac'
    if ! grep -Fxq "$line" "$rc" 2>/dev/null; then
        printf '\n%s\n' "$line" >> "$rc"
    fi
done
printf 'so101 установлен. Откройте новый терминал.\n'
