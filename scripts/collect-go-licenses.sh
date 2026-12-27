#!/bin/sh
# Collects the license texts of everything compiled into a Go program (Refs #3593).
# usage: collect-go-licenses.sh <program> <target folder> [<source folder> <version>]
#
# An image that ships a Go program has to ship the license texts of its modules as well. The modules are the ones
# ``go version -m`` reads from the program; go.mod also names modules used only by tests or on other platforms.
# <target folder>/<program>/<module>@<version>/ gets the license, copyright, patent and NOTICE files of a module
# from the module cache, go@<version>/ those of Go itself. Files of bundled code keep their folder.
# <source folder> and <version> belong to the main module; leave them out if it is not third-party code.
# A module without a license text of its own ends the script with exit 1 and a message that names it.
# Runs in the Alpine build stages of the Dockerfile: POSIX sh and the tools of BusyBox.
set -eu
export LC_ALL=C

license='license|licence|unlicense|copying|mit-license|license-mit|license\.apache-2\.0|aplv2|gplv3'
notice='notice|copyright|patents|third[-_]?party|attrib'
text_suffix='(\.(txt|md|rst))?$'

fail() {
    echo "collect-go-licenses: $*" >&2
    exit 1
}

collect() { # <source folder> <module>@<version> [<find option>...]
    from=$1 name=$2 own=
    shift 2
    [ -d "$from" ] || fail "$name is not in the module cache ($from)"
    files=$(cd "$from" && find . "$@" -type f ! -path '*/testdata/*' \
        | grep -iE "/($license|$notice)$text_suffix") || true
    while IFS= read -r file; do
        [ -n "$file" ] || continue
        mkdir -p "$target/$name/${file%/*}"
        cp "$from/$file" "$target/$name/$file"
        if printf '%s\n' "$file" | grep -qiE "^\./($license)$text_suffix" && grep -q '[[:alpha:]]' "$from/$file"; then
            own=yes
        fi
    done <<LIST
$files
LIST
    [ -n "$own" ] || fail "$name has no license text ($from)"
}

[ $# -eq 2 ] || [ $# -eq 4 ] || fail "usage: collect-go-licenses.sh <program> <target folder> [<source folder> <version>]"
program=$1 target=$2/${1##*/}
buildinfo=$(go version -m "$program")
# A line "=>" names the module that was compiled instead of the one above it.
modules=$(printf '%s\n' "$buildinfo" | awk -F '\t' '
    $2 == "dep" { if (module) print module; module = $3 "@" $4 }
    $2 == "=>" { module = $3 "@" $4 }
    END { if (module) print module }')
[ -n "$modules" ] || fail "$program names no modules"
go_version=$(printf '%s\n' "$buildinfo" | sed -n '1s/.*: go\([^ ]*\).*/\1/p')
go_root=$(go env GOROOT)
cache=$(go env GOMODCACHE)

collect "$go_root" "go@$go_version" -maxdepth 1
if [ $# -eq 4 ]; then
    collect "$3" "$(printf '%s\n' "$buildinfo" | awk -F '\t' '$2 == "mod" { print $3 }')@$4"
fi
count=0
while IFS= read -r module; do
    # In the folder names of the cache "!" and the small letter stand for a capital letter.
    collect "$cache/$(printf '%s\n' "$module" | sed 's/[A-Z]/!&/g' | tr '[:upper:]' '[:lower:]')" "$module"
    count=$((count + 1))
done <<LIST
$modules
LIST
chmod -R u=rwX,go=rX "$target"
echo "$program: license texts of $count modules and Go $go_version in $target"
