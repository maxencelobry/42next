#!/usr/bin/env bash
# Installs 42next in ~/.local/share/42next (hidden) and links the `42next`
# command in ~/.local/bin. No sudo. Works from a clone or piped:
#   curl -fsSL https://raw.githubusercontent.com/maxencelobry/42next/main/install.sh | bash
set -e
repo="https://github.com/maxencelobry/42next.git"
dir="$HOME/.local/share/42next"
old="$HOME/42next"
bin="$HOME/.local/bin"

# Inside the Born2beRoot VM (a Debian / Rocky server with two signs of the
# subject's setup): nothing needs installing on the server you defend, the
# server checks are one script run as root.
b2br_vm() {
	grep -qsE '^ID="?(debian|rocky)"?$' /etc/os-release || return 1
	grep -qsi microsoft /proc/version && return 1
	n=0
	grep -qsE '^[[:space:]]*Port[[:space:]]+4242([[:space:]]|$)' /etc/ssh/sshd_config /etc/ssh/sshd_config.d/* && n=$((n + 1))
	grep -qsE '^[[:space:]]*PASS_MAX_DAYS[[:space:]]+30([[:space:]]|$)' /etc/login.defs && n=$((n + 1))
	[ -d /var/log/sudo ] && n=$((n + 1))
	[ "$n" -ge 2 ]
}
if ! command -v node >/dev/null && b2br_vm; then
	raw="https://raw.githubusercontent.com/maxencelobry/42next/main/testers/born2beroot/check.sh"
	echo "This is your Born2beRoot VM: nothing to install here. Run the server checks"
	echo "(as root; they read the configuration and change nothing):"
	echo
	echo "  curl -fsSL $raw -o /tmp/check.sh && sudo bash /tmp/check.sh"
	echo
	echo "(without curl: busybox wget -qO /tmp/check.sh $raw && sudo bash /tmp/check.sh)"
	echo
	echo "With node installed (sudo apt install nodejs), 42next itself runs them too."
	exit 0
fi

command -v git >/dev/null || { echo "git is required"; exit 1; }
command -v node >/dev/null || { echo "node 18+ is required: https://nodejs.org/en/download"; exit 1; }
command -v python3 >/dev/null || { echo "python3 is required: https://www.python.org/downloads/"; exit 1; }

# local-clone mode only when this script is a real file next to bin/42next.js.
# Piped (curl | bash) there is no script file: never link the current folder.
src="${BASH_SOURCE[0]:-}"
here=""
if [ -n "$src" ] && [ -f "$src" ]; then
	here="$(cd "$(dirname "$src")" 2>/dev/null && pwd || true)"
fi
if [ -n "$here" ] && [ -f "$here/bin/42next.js" ]; then
	dir="$here"
else
	# older installs lived in ~/42next: move them out of sight
	if [ ! -e "$dir" ] && [ -d "$old/.git" ] \
		&& git -C "$old" remote get-url origin 2>/dev/null | grep -q "maxencelobry/42next"; then
		mkdir -p "$(dirname "$dir")"
		mv "$old" "$dir"
		echo "moved ~/42next to ~/.local/share/42next"
	fi
	# the last version that passed the CI (the stable branch), else main
	if [ -d "$dir/.git" ]; then
		# commits of this copy on no branch of GitHub, before the fetch
		own="$(git -C "$dir" rev-list --count HEAD --not --remotes 2>/dev/null || echo 1)"
		git -C "$dir" fetch --quiet origin
		up=origin/main
		git -C "$dir" rev-parse --verify --quiet refs/remotes/origin/stable >/dev/null && up=origin/stable
		# a rewritten history (no fast-forward): a clean copy with nothing of
		# its own takes the new one
		git -C "$dir" merge --ff-only --quiet "$up" 2>/dev/null \
			|| { [ "$own" = 0 ] && [ -z "$(git -C "$dir" status --porcelain --untracked-files=no)" ] \
				&& git -C "$dir" reset --quiet --hard "$up"; } || true
	else
		mkdir -p "$(dirname "$dir")"
		git clone --quiet "$repo" "$dir"
		if git -C "$dir" rev-parse --verify --quiet refs/remotes/origin/stable >/dev/null; then
			git -C "$dir" reset --quiet --hard origin/stable
		fi
	fi
fi

mkdir -p "$bin"
chmod +x "$dir/bin/42next.js" "$dir/bin/clean-pc.sh"
ln -sf "$dir/bin/42next.js" "$bin/42next"
# shortcuts: 42n always, and 42. When 42-cli has 42, it keeps its own
# 42cli name (made here if missing) and 42 opens 42next.
ln -sf "$dir/bin/42next.js" "$bin/42n"
short="42n"
cli="$(readlink "$bin/42" 2>/dev/null || true)"
case "$cli" in
	*/42-cli/*)
		[ -e "$bin/42cli" ] || [ -L "$bin/42cli" ] || ln -s "$cli" "$bin/42cli"
		ln -sf "$dir/bin/42next.js" "$bin/42"
		echo "42 now opens 42next; 42-cli stays available as 42cli"
		;;
esac
if [ "$(readlink "$bin/42" 2>/dev/null)" = "$dir/bin/42next.js" ]; then
	short="42n or 42"
elif [ ! -e "$bin/42" ] && [ ! -L "$bin/42" ] && ! command -v 42 >/dev/null 2>&1; then
	ln -s "$dir/bin/42next.js" "$bin/42"
	short="42n or 42"
fi
echo "42next installed: run it in a project folder with  42next  (or $short)"

case ":$PATH:" in
	*":$bin:"*) ;;
	*) echo "add this line to your ~/.zshrc or ~/.bashrc:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac

missing=""
for tool in cc make norminette valgrind flake8 mypy; do
	command -v "$tool" >/dev/null || missing="$missing $tool"
done
if [ -n "$missing" ]; then
	echo "optional, not found (those checks are skipped):$missing"
	# shellcheck disable=SC2086
	python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import core
print("\n".join("  " + x for x in core.install_hints(sys.argv[2:])))' \
		"$dir/testers/common" $missing 2>/dev/null || true
fi
