#!/bin/bash
# Headless, project-local build for macOS. No Homebrew or system installs.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $(uname -s) == Darwin ]] || { echo "This build is for macOS only"; exit 1; }
python3.12 -m venv .venv-v2
source .venv-v2/bin/activate
python -m pip install -r requirements-v2.txt
python -m pip check
export PATH="$VIRTUAL_ENV/bin:/usr/bin:$PATH"
export SUMO_HOME="$VIRTUAL_ENV/build/sumosrc"
mkdir -p "$VIRTUAL_ENV/build"
cd "$VIRTUAL_ENV/build"
if [[ ! -f xerces.tar.gz ]]; then
  curl -fLsS --retry 2 https://codeload.github.com/apache/xerces-c/tar.gz/refs/tags/v3.3.0 -o xerces.tar.gz
fi
echo "0f28ea2d7a0a3824d326c8bc4be26a3bb01dde289663beb6f15b241f80cbd3ae  xerces.tar.gz" | shasum -a 256 -c -
if [[ ! -d xerces-c-3.3.0 ]]; then tar xzf xerces.tar.gz; fi
if [[ ! -d sumosrc ]]; then
  /usr/bin/git clone --depth=1 --filter=blob:none --sparse --branch v1_20_0 \
    https://github.com/eclipse-sumo/sumo.git sumosrc
fi
[[ $(/usr/bin/git -C sumosrc rev-parse HEAD) == 96efa4d36d6c9af50710015bb725fc51730b582a ]]
/usr/bin/git -C sumosrc sparse-checkout set src build_config tools data
flags=(-DCMAKE_BUILD_TYPE=Release "-DCMAKE_CXX_FLAGS_RELEASE=-O1 -DNDEBUG" -DCMAKE_POLICY_VERSION_MINIMUM=3.5)
cmake -S xerces-c-3.3.0 -B xbuild "${flags[@]}" -DCMAKE_INSTALL_PREFIX="$VIRTUAL_ENV" -Dnetwork-accessor=socket
cmake --build xbuild -j "${JOBS:-4}" --target xerces-c
cmake --install xbuild/src
cmake -S sumosrc -B sbuild "${flags[@]}" -DCMAKE_PREFIX_PATH="$VIRTUAL_ENV" \
  -DCHECK_OPTIONAL_LIBS=OFF -DENABLE_PYTHON_BINDINGS=OFF -DENABLE_JAVA_BINDINGS=OFF
cmake --build sbuild -j "${JOBS:-4}" --target netconvert sumo
for binary in netconvert sumo; do
  dest="$VIRTUAL_ENV/bin/$binary"
  if [[ ! -e "$dest" ]]; then ln -s "../build/sumosrc/bin/$binary" "$dest"; fi
  "$dest" --version
done
