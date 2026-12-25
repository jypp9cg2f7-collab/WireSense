# WireSense third-party credits

WireSense thanks the maintainers and contributors of the projects below. This inventory covers the December 24, 2026 release. Versions come from package metadata where available. A name without a version identifies a component detected in the bundle. This credit list does not replace upstream license texts or notices.

## All platforms

The desktop interface uses [CPython](https://www.python.org/), tkinter and [Tcl/Tk](https://www.tcl-lang.org/). Network traffic parsing uses [Scapy](https://scapy.net/). HTTP requests and article parsing use Requests, urllib3, certifi, charset-normalizer, idna, Beautiful Soup and Soup Sieve. The Python runtime also includes typing-extensions.

Live capture relies on [Wireshark](https://www.wireshark.org/) and its dumpcap utility installed separately. Windows capture uses Npcap. These external tools have their own terms.

## macOS Apple Silicon

The local AI engine uses [Apple MLX](https://github.com/ml-explore/mlx) and [MLX-LM](https://github.com/ml-explore/mlx-lm), with Hugging Face Transformers and related libraries. The optional server uses FastAPI, Starlette and Pydantic.

Python distributions and detected modules in the macOS build staging directory

annotated-doc, annotated-types, anyio, beautifulsoup4 4.15.0, certifi, charset-normalizer, click 8.5.1, fastapi 0.165.1, filelock 4.3.3, fsspec, h11, hf-xet, httpcore2 2.18.0, httpx2 2.18.0, huggingface_hub 2.6.0, idna, jinja2 3.1.6, kernels 0.19.1, markdown-it-py, markupsafe 3.0.4, mdurl, mlx 0.32.5, mlx-lm 0.32.2, mlx-metal 0.32.5, numpy 2.5.5, opentelemetry_api 1.46.1, packaging 26.4, protobuf 7.36.2, pydantic 2.14.4, pydantic-core, pygments, python-multipart, pyyaml 6.0.4, regex 2026.12.2, requests 2.34.2, rich 15.0.0, safetensors 0.8.0, scapy 2.8.0, sentencepiece 0.2.3, setuptools, shellingham, soupsieve, starlette 1.10.0, tokenizers 0.23.3, tqdm 4.70.1, transformers 5.26.0, truststore, typer 0.29.3, typing-extensions, typing-inspection, urllib3, wheel.

Native components include OpenSSL, Zstandard, JACCL, MLX, Python and Tcl/Tk. The native sidebar uses Apple Swift and AppKit.

## Windows and Linux

The local GGUF engine uses [llama.cpp b13525](https://github.com/ggml-org/llama.cpp/releases/tag/b13525) and GGML, with CPU and Vulkan backends. The model weights are downloaded separately.

### Windows x64

The portable distribution bundles CPython 3.12, Tcl/Tk 8.6 and the LLVM OpenMP runtime. Python packages included in the ZIP

beautifulsoup4 4.15.0, certifi 2026.11.20, charset-normalizer 3.5.3, idna 3.22, pip 26.3.1, requests 2.34.2, scapy 2.8.0, soupsieve 4.1.6, typing_extensions 4.16.0, urllib3 2.8.1.

The bundled pip distribution includes vendored projects with license files for cachecontrol, certifi, distlib, distro, idna, packaging, pkg_resources, platformdirs, pygments, pyproject_hooks, requests, resolvelib, rich, tomli, tomli_w, truststore, urllib3.

Native Python runtime libraries include libcrypto-3-x64.dll, libffi-8.dll, libssl-3-x64.dll, sqlite3.dll, tcl86t.dll, tk86t.dll, zlib1.dll. Microsoft Visual C++ runtime components are also present.

### Linux x86-64

The Linux build bundles CPython 3.11, Tcl/Tk 8.6 and the common Python dependencies listed above. Other native components include BLT, Xlib, libXau, libXdmcp, libXext, libXft, libXrender, libXScrnSaver, Brotli, libbsd, bzip2, OpenSSL, Expat, libffi, Fontconfig, FreeType, XZ Utils (liblzma), libmd, libpng, GNU Readline, ncurses (libtinfo), libuuid and zlib.

## Build tools and model authors

The Mac and Linux builds use [PyInstaller](https://pyinstaller.org/) and PyInstaller Hooks Contrib. The Windows ZIP uses Python packaging tools.

The selectable models come from the Qwen team, Meta (Llama), Google (Gemma), Hugging Face (SmolLM2), TinyLlama and the MLX Community. Model licenses and attribution requirements vary by model. See the individual model cards for details.

## Distribution notes

The Windows package identifies Scapy 2.8.0 as GPL-2.0-only. The Linux package also includes GNU Readline. Review the applicable distribution terms for those components, including source availability, before relying on this credit list for a proprietary distribution. Check all bundled license files and notices separately.
