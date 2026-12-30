#!/bin/bash
# Build an Ubuntu package: packaging/build_deb.sh [output folder].  Needs only dpkg-deb and python3.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-$here/dist}
version=$(sed -n 's/^version = "\(.*\)"/\1/p' "$here/pyproject.toml")
grep -q "__version__ = \"$version\"" "$here/src/rosmedic/__init__.py" || { echo "version differs between pyproject.toml and __init__.py" >&2; exit 1; }
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
lib=$root/usr/lib/python3/dist-packages
install -d "$lib/rosmedic/rules" "$root/usr/bin" "$root/DEBIAN" "$root/usr/share/doc/rosmedic" "$root/usr/share/man/man1" "$root/usr/share/bash-completion/completions"
install -m 644 "$here"/src/rosmedic/*.py "$lib/rosmedic/"
install -m 644 "$here"/src/rosmedic/rules/*.py "$lib/rosmedic/rules/"
printf '#!/usr/bin/python3\nimport sys\nfrom rosmedic.cli import main\nsys.exit(main())\n' > "$root/usr/bin/rosmedic"
chmod 755 "$root/usr/bin/rosmedic"
install -m 644 "$here/LICENSE" "$root/usr/share/doc/rosmedic/copyright"
gzip -9nc "$here/CHANGELOG.md" > "$root/usr/share/doc/rosmedic/changelog.gz"
gzip -9nc "$here/packaging/rosmedic.1" > "$root/usr/share/man/man1/rosmedic.1.gz"
install -m 644 "$here/packaging/rosmedic.bash" "$root/usr/share/bash-completion/completions/rosmedic"
cat > "$root/DEBIAN/control" <<CONTROL
Package: rosmedic
Version: $version
Section: devel
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), python3-yaml
Recommends: python3-colcon-common-extensions
Suggests: gdb, python3-rosdep
Maintainer: Muhammad Imad <61491400+imdsafi09@users.noreply.github.com>
Homepage: https://github.com/imdsafi09/rosmedic
Description: Find out why a ROS 2 build or launch failed, and fix it
 rosmedic runs a failing colcon or ros2 command, finds the first cause in its
 output, fixes the source, runs the same command again, and takes the change
 back if it did not help. It also checks recordings and writes RViz and
 Foxglove setups for them.
CONTROL
printf '#!/bin/sh\nset -e\npy3compile -p rosmedic 2>/dev/null || true\n' > "$root/DEBIAN/postinst"
printf '#!/bin/sh\nset -e\npy3clean -p rosmedic 2>/dev/null || true\n' > "$root/DEBIAN/prerm"
chmod 755 "$root/DEBIAN/postinst" "$root/DEBIAN/prerm"
mkdir -p "$out"
dpkg-deb --root-owner-group --build "$root" "$out/rosmedic_${version}_all.deb"
