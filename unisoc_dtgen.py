#!/usr/bin/env python3
"""
Unisoc Device Tree Generator v2
=================================
Gera device tree AOSP/LineageOS/TWRP para dispositivos Unisoc (Spreadtrum).

Fontes de informação suportadas:
  1. fastboot getvar all   → detecta partições, tamanhos, AVB, A/B slot
  2. ADB (dispositivo ligado) → puxa build.prop, fstab, kernel, blobs
  3. ROM stock (dump local)   → extrai .pac, zip, img, system.img, vendor.img
  4. Manual (interativo)      → inserção manual dos dados

SoCs suportados:
  T606, T610, T612, T616, T618, T700, T760, T820
  SC9863A, SC9832E, SC7731E, SC9820E, SC9850, SC9853I
  UMS9230, UMS9620
"""

import os, sys, re, json, shutil, struct, zipfile, subprocess, argparse, textwrap
from pathlib import Path
from typing import Optional

# ─────────────────────────────────────────────────────────────────
# Cores ANSI para terminal
# ─────────────────────────────────────────────────────────────────
G = "\033[92m"   # verde
Y = "\033[93m"   # amarelo
R = "\033[91m"   # vermelho
C = "\033[96m"   # ciano
B = "\033[1m"    # negrito
E = "\033[0m"    # reset

def ok(msg):  print(f"{G}  ✔  {msg}{E}")
def info(msg):print(f"{C}  ℹ  {msg}{E}")
def warn(msg):print(f"{Y}  ⚠  {msg}{E}")
def err(msg): print(f"{R}  ✖  {msg}{E}")
def hdr(msg): print(f"\n{B}{C}{'─'*55}\n  {msg}\n{'─'*55}{E}")

def ask(prompt: str, default: str = "") -> str:
    marker = f"[{default}]" if default else ""
    val = input(f"  {C}?{E} {prompt} {Y}{marker}{E}: ").strip()
    return val if val else default

def ask_yn(prompt: str, default: bool = True) -> bool:
    d = "S/n" if default else "s/N"
    val = input(f"  {C}?{E} {prompt} [{d}]: ").strip().lower()
    if not val:
        return default
    return val in ("s", "y", "sim", "yes")

def run(cmd: list, capture=True, timeout=30) -> tuple[int, str, str]:
    """Executa um comando e retorna (returncode, stdout, stderr)."""
    try:
        r = subprocess.run(cmd, capture_output=capture, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except FileNotFoundError:
        return -1, "", f"Comando não encontrado: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return -1, "", "Timeout"
    except Exception as ex:
        return -1, "", str(ex)

def mkdir(p: Path):
    p.mkdir(parents=True, exist_ok=True)

def write(p: Path, content: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")
    ok(p)

# ─────────────────────────────────────────────────────────────────
# Mapa de SoCs Unisoc
# ─────────────────────────────────────────────────────────────────
UNISOC_SOC_MAP = {
    "t606":   {"platform": "ums512",  "arch": "arm64", "cpu": "cortex-a55", "bits": 64},
    "t610":   {"platform": "ums512",  "arch": "arm64", "cpu": "cortex-a75", "bits": 64},
    "t612":   {"platform": "ums512",  "arch": "arm64", "cpu": "cortex-a55", "bits": 64},
    "t616":   {"platform": "ums512",  "arch": "arm64", "cpu": "cortex-a75", "bits": 64},
    "t618":   {"platform": "ums512",  "arch": "arm64", "cpu": "cortex-a75", "bits": 64},
    "t700":   {"platform": "ums9230", "arch": "arm64", "cpu": "cortex-a55", "bits": 64},
    "t760":   {"platform": "ums9620", "arch": "arm64", "cpu": "cortex-a76", "bits": 64},
    "t820":   {"platform": "ums9620", "arch": "arm64", "cpu": "cortex-a76", "bits": 64},
    "sc9863a":{"platform": "sp9863a", "arch": "arm64", "cpu": "cortex-a55", "bits": 64},
    "sc9832e":{"platform": "sp9832e", "arch": "arm",   "cpu": "cortex-a53", "bits": 32},
    "sc7731e":{"platform": "sp7731e", "arch": "arm",   "cpu": "cortex-a7",  "bits": 32},
    "sc9820e":{"platform": "sp9820e", "arch": "arm64", "cpu": "cortex-a53", "bits": 64},
    "sc9850": {"platform": "sp9850",  "arch": "arm64", "cpu": "cortex-a53", "bits": 64},
    "sc9853i":{"platform": "sp9853i", "arch": "arm64", "cpu": "cortex-a53", "bits": 64},
    "ums9230":{"platform": "ums9230", "arch": "arm64", "cpu": "cortex-a55", "bits": 64},
    "ums9620":{"platform": "ums9620", "arch": "arm64", "cpu": "cortex-a76", "bits": 64},
}

def detect_soc_from_props(props: dict) -> tuple[str, dict]:
    candidates = [
        props.get("ro.board.platform", ""),
        props.get("ro.hardware", ""),
        props.get("ro.chipname", ""),
        props.get("ro.product.board", ""),
        props.get("ro.soc.model", ""),
    ]
    for c in candidates:
        key = c.lower().replace("-", "").replace("_", "").replace(" ", "")
        for soc_key, soc_info in UNISOC_SOC_MAP.items():
            if soc_key in key or key in soc_key:
                return soc_key, soc_info
    return "sc9863a", UNISOC_SOC_MAP["sc9863a"]

def parse_build_prop(text: str) -> dict:
    props = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            props[k.strip()] = v.strip()
    return props

# ─────────────────────────────────────────────────────────────────
# FONTE 1 — fastboot getvar all
# ─────────────────────────────────────────────────────────────────

def check_fastboot() -> bool:
    rc, out, _ = run(["fastboot", "devices"])
    return rc == 0

def fastboot_getvar_all() -> dict:
    """Executa 'fastboot getvar all' e parseia as variáveis."""
    hdr("FONTE 1 — fastboot getvar all")
    info("Aguardando dispositivo em modo fastboot...")
    info("  Cole o dispositivo via USB com bootloader desbloqueado.")

    rc, out, err_str = run(["fastboot", "devices"], timeout=10)
    if rc != 0 or not out.strip():
        warn("Nenhum dispositivo fastboot detectado.")
        warn(f"  Erro: {err_str}")
        return {}

    devices = [l for l in out.splitlines() if l.strip()]
    print(f"  Dispositivos encontrados:")
    for d in devices:
        print(f"    {G}{d}{E}")

    # getvar all — a saída vai para stderr no fastboot
    rc2, stdout2, stderr2 = run(["fastboot", "getvar", "all"], timeout=20)
    raw = stderr2 + "\n" + stdout2  # fastboot escreve em stderr

    vars_ = {}
    for line in raw.splitlines():
        m = re.match(r"\(bootloader\)\s*([^:]+):\s*(.*)", line)
        if not m:
            m = re.match(r"([^:]+):\s*(.*)", line)
        if m:
            k = m.group(1).strip()
            v = m.group(2).strip()
            vars_[k] = v

    if not vars_:
        warn("Não foi possível parsear 'fastboot getvar all'.")
        return {}

    hdr("Variáveis fastboot capturadas")
    for k, v in sorted(vars_.items()):
        print(f"  {C}{k:<45}{E} {v}")

    return vars_

def info_from_fastboot(vars_: dict) -> dict:
    """Extrai informações úteis das variáveis fastboot."""
    result = {}

    # Produto / codename
    for key in ("product", "variant", "ro.product.device", "ro.build.product"):
        if key in vars_:
            result["codename"] = vars_[key]
            break

    # Fabricante
    for key in ("ro.product.manufacturer", "manufacturer"):
        if key in vars_:
            result["oem"] = vars_[key].lower()
            break

    # Modelo
    for key in ("ro.product.model", "model"):
        if key in vars_:
            result["model"] = vars_[key]
            break

    # A/B slots
    result["ab_update"] = vars_.get("slot-count", "0") not in ("0", "1", "")
    if "current-slot" in vars_:
        result["current_slot"] = vars_["current-slot"]

    # Tamanhos de partição (em hex ou decimal)
    partition_keys = [k for k in vars_ if k.startswith("partition-size:")]
    result["partitions"] = {}
    for pk in partition_keys:
        part_name = pk.replace("partition-size:", "")
        size_str  = vars_[pk]
        try:
            size = int(size_str, 16) if size_str.startswith("0x") else int(size_str)
        except ValueError:
            size = 0
        result["partitions"][part_name] = size

    # AVB
    result["avb"] = vars_.get("avb-version", "") != ""

    # Secure boot
    result["secure_boot"] = vars_.get("secure-boot", "no").lower() in ("yes", "true", "1")

    # Unlocked
    result["unlocked"] = vars_.get("unlocked", "no").lower() in ("yes", "true", "1")

    # Versão do Android
    result["android_ver"] = vars_.get("ro.build.version.release", "")

    # SoC
    for key in ("ro.board.platform", "ro.hardware", "ro.chipname"):
        if key in vars_:
            soc_raw = vars_[key]
            soc_id, soc_info = detect_soc_from_props({key: soc_raw})
            result["soc_id"]   = soc_id
            result["soc_info"] = soc_info
            break

    return result

# ─────────────────────────────────────────────────────────────────
# FONTE 2 — ADB (dispositivo ligado no Android)
# ─────────────────────────────────────────────────────────────────

def check_adb() -> bool:
    rc, out, _ = run(["adb", "devices"])
    return rc == 0

def adb_devices() -> list[str]:
    rc, out, _ = run(["adb", "devices"])
    devs = []
    for line in out.splitlines()[1:]:
        if "\tdevice" in line:
            devs.append(line.split("\t")[0].strip())
    return devs

def adb_shell(cmd: str, serial: str = "") -> str:
    base = ["adb"]
    if serial:
        base += ["-s", serial]
    base += ["shell", cmd]
    rc, out, _ = run(base, timeout=30)
    return out

def adb_pull(remote: str, local: str, serial: str = "") -> bool:
    base = ["adb"]
    if serial:
        base += ["-s", serial]
    base += ["pull", remote, local]
    rc, out, err_str = run(base, timeout=120)
    return rc == 0

def collect_from_adb(workdir: Path) -> dict:
    hdr("FONTE 2 — ADB (dispositivo conectado)")

    devs = adb_devices()
    if not devs:
        warn("Nenhum dispositivo ADB detectado. Verifique depuração USB.")
        return {}

    serial = devs[0]
    if len(devs) > 1:
        print("  Múltiplos dispositivos detectados:")
        for i, d in enumerate(devs):
            print(f"    [{i}] {d}")
        idx = ask("Escolha o índice do dispositivo", "0")
        serial = devs[int(idx)]

    info(f"Usando dispositivo: {serial}")

    result = {}
    tmp = workdir / "adb_pull"
    mkdir(tmp)

    # --- build.prop ---
    info("Puxando build.prop…")
    for path in ("/system/build.prop", "/vendor/build.prop", "/product/build.prop"):
        dest = tmp / Path(path).name
        if adb_pull(path, str(dest), serial):
            ok(f"  {path}")
            props = parse_build_prop(dest.read_text(errors="replace"))
            result.setdefault("props", {}).update(props)

    if "props" in result:
        p = result["props"]
        result["codename"]    = p.get("ro.product.device", "")
        result["oem"]         = p.get("ro.product.manufacturer", "").lower()
        result["model"]       = p.get("ro.product.model", "")
        result["android_ver"] = p.get("ro.build.version.release", "")
        soc_id, soc_info      = detect_soc_from_props(p)
        result["soc_id"]      = soc_id
        result["soc_info"]    = soc_info

    # --- fstab ---
    info("Procurando fstab…")
    fstab_out = adb_shell("find /vendor/etc /etc -name 'fstab.*' 2>/dev/null", serial)
    fstab_lines = []
    for fp in fstab_out.splitlines():
        fp = fp.strip()
        if fp:
            dest = tmp / ("fstab_" + Path(fp).name)
            if adb_pull(fp, str(dest), serial):
                ok(f"  {fp}")
                fstab_lines.append(dest.read_text(errors="replace"))
    result["fstab_raw"] = "\n".join(fstab_lines)

    # --- Tamanhos de partição via /proc/partitions ---
    info("Lendo /proc/partitions…")
    proc_parts = adb_shell("cat /proc/partitions", serial)
    result["proc_partitions"] = proc_parts

    partitions = {}
    for line in proc_parts.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[0].isdigit():
            try:
                blocks = int(parts[2])
                name   = parts[3]
                partitions[name] = blocks * 1024  # bytes
            except ValueError:
                pass
    result["partitions"] = partitions

    # --- A/B slots ---
    slot = adb_shell("getprop ro.boot.slot_suffix", serial).strip()
    result["ab_update"]    = slot in ("_a", "_b")
    result["current_slot"] = slot

    # --- AVB ---
    avb = adb_shell("getprop ro.boot.verifiedbootstate", serial).strip()
    result["avb"] = avb != ""

    # --- kernel via /proc/config.gz ---
    info("Tentando extrair /proc/config.gz…")
    cfg_dest = tmp / "config.gz"
    if adb_pull("/proc/config.gz", str(cfg_dest), serial):
        ok("  /proc/config.gz extraído")
        result["kernel_config_gz"] = str(cfg_dest)

    # --- Kernel prebuilt via /proc/bootimage ---
    info("Tentando extrair boot.img para kernel prebuilt…")
    # Descobrir qual bloco é a partição boot
    boot_block = adb_shell(
        "find /dev/block/platform -name 'boot' -o -name 'boot_a' 2>/dev/null | head -1",
        serial
    ).strip()
    if boot_block:
        boot_dest = tmp / "boot.img"
        rc, _, _e = run(["adb", "-s", serial, "shell",
                          f"su -c 'dd if={boot_block} of=/sdcard/boot.img bs=4096'"], timeout=60)
        if rc == 0:
            adb_pull("/sdcard/boot.img", str(boot_dest), serial)
            if boot_dest.exists():
                ok("  boot.img extraído (necessário root)")
                result["boot_img"] = str(boot_dest)
    else:
        warn("  Partição boot não localizada automaticamente")

    # --- HAL manifest ---
    info("Puxando manifest HIDL…")
    for mf in ("/vendor/manifest.xml", "/vendor/etc/vintf/manifest.xml"):
        dest = tmp / "manifest.xml"
        if adb_pull(mf, str(dest), serial):
            ok(f"  {mf}")
            result["hidl_manifest"] = dest.read_text(errors="replace")
            break

    # --- Listar blobs proprietários chave ---
    info("Inventariando blobs em /vendor/lib…")
    libs = adb_shell("ls /vendor/lib/ /vendor/lib64/ 2>/dev/null | grep -E '\\.so$'", serial)
    result["vendor_libs"] = [l.strip() for l in libs.splitlines() if l.strip().endswith(".so")]

    return result

# ─────────────────────────────────────────────────────────────────
# FONTE 3 — ROM stock (arquivo local: .zip, .pac, .img)
# ─────────────────────────────────────────────────────────────────

def detect_rom_type(path: Path) -> str:
    suf = path.suffix.lower()
    if suf == ".pac":   return "pac"
    if suf == ".zip":   return "zip"
    if suf == ".img":   return "img"
    if suf == ".gz":    return "gz"
    if path.is_dir():   return "dir"
    return "unknown"

def extract_rom_zip(rom_path: Path, workdir: Path) -> Path:
    """Extrai ROM stock em formato ZIP (OTA / factory)."""
    info(f"Extraindo ZIP: {rom_path.name}…")
    dest = workdir / "rom_extracted"
    mkdir(dest)
    with zipfile.ZipFile(rom_path, "r") as zf:
        members = zf.namelist()
        # Extrair arquivos importantes seletivamente
        wanted = [m for m in members if any(
            m.endswith(x) for x in
            (".prop", "build.prop", "fstab", "fstab.", "manifest.xml",
             "system.img", "vendor.img", "boot.img", "vbmeta.img", ".rc")
        )]
        for w in wanted[:50]:  # limitar extração
            try:
                zf.extract(w, dest)
                ok(f"  {w}")
            except Exception:
                pass
    return dest

def extract_pac_partitions(pac_path: Path, workdir: Path) -> Path:
    """
    Parseia o formato PAC (Spreadtrum/Unisoc).
    Estrutura: header 256 bytes + N entradas de 0x184 bytes + dados
    """
    hdr_txt = f"Extraindo PAC: {pac_path.name}"
    hdr(hdr_txt)
    dest = workdir / "pac_extracted"
    mkdir(dest)

    with open(pac_path, "rb") as f:
        data = f.read()

    # Assinatura PAC: bytes 0-11 = "SPRD-PACKET" ou similar
    magic = data[:12]
    info(f"  Magic bytes: {magic!r}")

    # Header PAC (simplificado — varia entre versões do Spreadtrum)
    # Offset 0x104 = número de partições (uint32 LE)
    try:
        num_parts = struct.unpack_from("<I", data, 0x104)[0]
        if num_parts > 100 or num_parts == 0:
            raise ValueError(f"num_parts inválido: {num_parts}")
        info(f"  Número de partições: {num_parts}")

        ENTRY_SIZE = 0x184
        HEADER_SIZE = 0x174  # tamanho do cabeçalho antes das entradas

        for i in range(num_parts):
            entry_off = HEADER_SIZE + i * ENTRY_SIZE
            if entry_off + ENTRY_SIZE > len(data):
                break
            entry = data[entry_off : entry_off + ENTRY_SIZE]

            # Nome: UTF-16LE nos primeiros 256 bytes
            name_raw = entry[0:256]
            try:
                name = name_raw.decode("utf-16-le").rstrip("\x00").strip()
            except Exception:
                name = f"part_{i}"

            # Offset e tamanho dos dados (uint32 LE em offsets 0x10C e 0x110)
            try:
                file_off  = struct.unpack_from("<I", entry, 0x10C)[0]
                file_size = struct.unpack_from("<I", entry, 0x110)[0]
            except struct.error:
                continue

            if not name or file_size == 0:
                continue

            safe_name = re.sub(r"[^\w\-.]", "_", name)
            out_file  = dest / f"{safe_name}.img"

            if file_off + file_size <= len(data):
                out_file.write_bytes(data[file_off : file_off + file_size])
                ok(f"  [{i:02d}] {name:<20} offset=0x{file_off:08X} size={file_size//1024}KB → {out_file.name}")
            else:
                warn(f"  [{i:02d}] {name} — offset fora dos limites, ignorado")

    except Exception as ex:
        warn(f"  Falha no parse estrutural do PAC: {ex}")
        warn("  Tentando extração por varredura de assinaturas…")
        # Fallback: procurar assinaturas de partições conhecidas no binário
        _pac_scan_fallback(data, dest)

    return dest

def _pac_scan_fallback(data: bytes, dest: Path):
    """Busca por assinaturas EXT4, F2FS, sparse, etc. dentro do PAC."""
    sigs = {
        b"\x53\xEF":        "ext4",       # EXT4 magic offset 0x438
        b"\x10\x20\xF5\xF2":  "f2fs",
        b"\x3A\xFF\x26\xED": "sparse",    # Android sparse image
        b"ANDROID!":        "boot",
    }
    found = 0
    for sig, kind in sigs.items():
        pos = 0
        while True:
            idx = data.find(sig, pos)
            if idx == -1:
                break
            out = dest / f"scan_{kind}_{found:03d}_0x{idx:08X}.img"
            end = min(idx + 64 * 1024 * 1024, len(data))
            out.write_bytes(data[idx:end])
            ok(f"  Scan [{kind}] @ 0x{idx:08X} → {out.name}")
            found += 1
            pos = idx + 1
            if found > 20:
                break

def mount_ext4_and_pull(img_path: Path, workdir: Path, label: str) -> dict:
    """Tenta montar imagem EXT4 (Linux) e extrair arquivos chave."""
    mount_pt = workdir / f"mnt_{label}"
    mkdir(mount_pt)
    props = {}

    # Verificar se é sparse primeiro
    with open(img_path, "rb") as f:
        magic = f.read(4)

    sparse_magic = b"\x3A\xFF\x26\xED"
    actual_img   = img_path

    if magic == sparse_magic:
        info(f"  {label}: imagem sparse, convertendo…")
        conv = workdir / f"{label}_raw.img"
        rc, _, _e = run(["simg2img", str(img_path), str(conv)], timeout=300)
        if rc == 0:
            ok(f"  Convertido para raw: {conv.name}")
            actual_img = conv
        else:
            warn(f"  simg2img não disponível ou falhou — instale android-tools")

    # Tentar montar via debugfs (sem root)
    info(f"  Extraindo arquivos de {label} via debugfs…")
    wanted_files = [
        "build.prop",
        "etc/build.prop",
        "etc/vintf/manifest.xml",
        "etc/fstab",
    ]
    for wf in wanted_files:
        dest_f = workdir / f"{label}_{Path(wf).name}"
        rc, _, _ = run(
            ["debugfs", "-R", f"dump /{wf} {dest_f}", str(actual_img)],
            timeout=30
        )
        if rc == 0 and dest_f.exists() and dest_f.stat().st_size > 0:
            ok(f"  {label}/{wf} extraído")
            if "build.prop" in wf:
                props.update(parse_build_prop(dest_f.read_text(errors="replace")))

    return props

def collect_from_rom(rom_path: Path, workdir: Path) -> dict:
    hdr(f"FONTE 3 — ROM stock: {rom_path.name}")
    result = {}
    rom_type = detect_rom_type(rom_path)
    info(f"Tipo detectado: {rom_type.upper()}")

    ext_dir = workdir / "rom_work"

    if rom_type == "zip":
        ext_dir = extract_rom_zip(rom_path, workdir)
    elif rom_type == "pac":
        ext_dir = extract_pac_partitions(rom_path, workdir)
    elif rom_type == "img":
        ext_dir = workdir / "rom_work"
        mkdir(ext_dir)
        shutil.copy(rom_path, ext_dir / rom_path.name)
    elif rom_type == "dir":
        ext_dir = rom_path
    else:
        warn(f"Formato não reconhecido: {rom_path.suffix}")
        return result

    # Procurar build.prop dentro da pasta extraída
    props = {}
    for bp in sorted(ext_dir.rglob("build.prop")):
        info(f"  Lendo {bp}…")
        props.update(parse_build_prop(bp.read_text(errors="replace")))
        ok(f"  {bp}")

    if props:
        result["props"] = props
        result["codename"]    = props.get("ro.product.device", "")
        result["oem"]         = props.get("ro.product.manufacturer", "").lower()
        result["model"]       = props.get("ro.product.model", "")
        result["android_ver"] = props.get("ro.build.version.release", "")
        soc_id, soc_info      = detect_soc_from_props(props)
        result["soc_id"]      = soc_id
        result["soc_info"]    = soc_info

    # Procurar fstab
    for fb in ext_dir.rglob("fstab.*"):
        result["fstab_raw"] = fb.read_text(errors="replace")
        ok(f"  fstab: {fb}")
        break

    # Procurar imagens de partição para tamanho
    partitions = {}
    for img in ext_dir.rglob("*.img"):
        if img.stat().st_size > 0:
            partitions[img.stem] = img.stat().st_size
            # Tentar extrair props de system/vendor
            if img.stem in ("system", "vendor"):
                extra = mount_ext4_and_pull(img, workdir, img.stem)
                props.update(extra)

    result["partitions"] = partitions
    result["rom_extracted_dir"] = str(ext_dir)

    # Procurar boot.img para extrair kernel
    for bi in ext_dir.rglob("boot*.img"):
        result["boot_img"] = str(bi)
        ok(f"  boot.img encontrado: {bi}")
        break

    # Tentar extrair kernel do boot.img com AIK-like manual
    if "boot_img" in result:
        kernel = _extract_kernel_from_boot(Path(result["boot_img"]), workdir)
        if kernel:
            result["kernel_path"] = str(kernel)

    # Manifest HIDL
    for mf in ext_dir.rglob("manifest.xml"):
        result["hidl_manifest"] = mf.read_text(errors="replace")
        ok(f"  manifest.xml: {mf}")
        break

    return result

def _extract_kernel_from_boot(boot_img: Path, workdir: Path) -> Optional[Path]:
    """Extrai o kernel raw de um boot.img Android (formato AOSP)."""
    info("  Tentando extrair kernel do boot.img…")
    try:
        with open(boot_img, "rb") as f:
            header = f.read(2048)

        # Magic: ANDROID!
        if not header.startswith(b"ANDROID!"):
            warn("  boot.img não tem magic ANDROID! — possivelmente comprimido ou sparse")
            return None

        # Parsear header v0/v1/v2 (little-endian)
        # Offset 8: kernel_size, offset 12: kernel_addr, offset 64: page_size
        kernel_size = struct.unpack_from("<I", header, 8)[0]
        page_size   = struct.unpack_from("<I", header, 64)[0] or 4096

        # Offset do kernel = 1 page (header)
        kernel_offset = page_size
        kernel_out    = workdir / "kernel"

        with open(boot_img, "rb") as f:
            f.seek(kernel_offset)
            kernel_data = f.read(kernel_size)

        kernel_out.write_bytes(kernel_data)
        ok(f"  Kernel extraído: {kernel_out} ({kernel_size//1024} KB)")
        return kernel_out

    except Exception as ex:
        warn(f"  Falha ao extrair kernel: {ex}")
        return None

# ─────────────────────────────────────────────────────────────────
# Parse do fstab para BoardConfig
# ─────────────────────────────────────────────────────────────────

def parse_fstab(fstab_raw: str) -> dict:
    """Extrai informações úteis do fstab para o BoardConfig."""
    result = {
        "dynamic": False,
        "ab":      False,
        "f2fs":    False,
        "ext4":    True,
    }
    for line in fstab_raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cols = line.split()
        if len(cols) < 4:
            continue
        fs = cols[2].lower()
        flags = " ".join(cols[3:]).lower()
        if "f2fs" in fs:
            result["f2fs"] = True
        if "logical" in flags or "super" in cols[0].lower():
            result["dynamic"] = True
        if "slot" in cols[0] or "_a" in cols[0]:
            result["ab"] = True
    return result

# ─────────────────────────────────────────────────────────────────
# Geradores de arquivos do device tree
# ─────────────────────────────────────────────────────────────────

def gen_android_mk(root: Path, oem: str, codename: str):
    write(root / "Android.mk", f"""\
        LOCAL_PATH := $(call my-dir)
        ifeq ($(TARGET_DEVICE),{codename})
        include $(call all-makefiles-under,$(LOCAL_PATH))
        endif
    """)

def gen_androidproducts_mk(root: Path, codename: str):
    write(root / "AndroidProducts.mk", f"""\
        PRODUCT_MAKEFILES := \\
            $(LOCAL_DIR)/aosp_{codename}.mk

        COMMON_LUNCH_CHOICES := \\
            aosp_{codename}-user \\
            aosp_{codename}-userdebug \\
            aosp_{codename}-eng
    """)

def gen_board_config(root: Path, ctx: dict):
    codename  = ctx["codename"]
    soc_id    = ctx["soc_id"]
    info_soc  = ctx["soc_info"]
    platform  = info_soc["platform"]
    arch      = info_soc["arch"]
    cpu       = info_soc["cpu"]
    is_64     = info_soc["bits"] == 64
    ab        = ctx.get("ab_update", False)
    avb       = ctx.get("avb", True)
    dynamic   = ctx.get("dynamic_partitions", True)
    f2fs      = ctx.get("f2fs", True)

    parts     = ctx.get("partitions", {})

    def sz(name: str, default: int) -> int:
        for k in (name, name + "_a", name + "_b"):
            if k in parts and parts[k] > 0:
                return parts[k]
        return default

    boot_sz   = sz("boot",     67108864)
    rec_sz    = sz("recovery", 67108864)
    sys_sz    = sz("system",   3221225472)
    vnd_sz    = sz("vendor",   536870912)
    data_sz   = sz("userdata", 11811160064)
    super_sz  = sz("super",    4294967296)

    lines = [
        "# ============================================================",
        f"# BoardConfig.mk — {codename} | Unisoc {soc_id.upper()}",
        "# ============================================================",
        "",
        "# Architecture",
        f"TARGET_ARCH            := {arch}",
        f"TARGET_ARCH_VARIANT    := {arch}",
        f"TARGET_CPU_ABI         := {'arm64-v8a' if is_64 else 'armeabi-v7a'}",
        f"TARGET_CPU_ABI2        := {'armeabi-v7a' if is_64 else 'armeabi'}",
        f"TARGET_CPU_VARIANT     := {cpu}",
    ]
    if is_64:
        lines += [
            "",
            "TARGET_2ND_ARCH         := arm",
            "TARGET_2ND_ARCH_VARIANT := armv8-a",
            "TARGET_2ND_CPU_ABI      := armeabi-v7a",
            "TARGET_2ND_CPU_ABI2     := armeabi",
            "TARGET_2ND_CPU_VARIANT  := cortex-a55",
        ]
    lines += [
        "",
        "# Platform",
        f"TARGET_BOARD_PLATFORM       := {platform}",
        f"TARGET_BOOTLOADER_BOARD_NAME := {codename}",
        "TARGET_NO_BOOTLOADER        := true",
        "",
        "# Kernel",
        "BOARD_KERNEL_IMAGE_NAME     := Image.gz",
        f"TARGET_PREBUILT_KERNEL      := device/$(PRODUCT_BRAND)/{codename}/prebuilt/kernel",
        "BOARD_KERNEL_BASE           := 0x00000000",
        "BOARD_KERNEL_PAGESIZE       := 4096",
        "BOARD_KERNEL_OFFSET         := 0x00008000",
        "BOARD_RAMDISK_OFFSET        := 0x05400000",
        "BOARD_KERNEL_TAGS_OFFSET    := 0x00000100",
        "BOARD_KERNEL_CMDLINE        := console=ttyS1,115200n8 \\",
        "                               androidboot.selinux=permissive \\",
        "                               loglevel=7",
    ]
    if ab:
        lines += [
            "",
            "# A/B OTA",
            "AB_OTA_UPDATER          := true",
            "AB_OTA_PARTITIONS       := boot system vendor",
            "BOARD_USES_RECOVERY_AS_BOOT := true",
            "TARGET_NO_RECOVERY      := true",
        ]
    lines += [
        "",
        "# Partitions",
        f"BOARD_BOOTIMAGE_PARTITION_SIZE     := {boot_sz}",
    ]
    if not ab:
        lines.append(f"BOARD_RECOVERYIMAGE_PARTITION_SIZE := {rec_sz}")
    lines += [
        f"BOARD_SYSTEMIMAGE_PARTITION_SIZE   := {sys_sz}",
        f"BOARD_VENDORIMAGE_PARTITION_SIZE   := {vnd_sz}",
        f"BOARD_USERDATAIMAGE_PARTITION_SIZE := {data_sz}",
        "BOARD_FLASH_BLOCK_SIZE             := 131072",
        "",
        "BOARD_SYSTEMIMAGE_FILE_SYSTEM_TYPE := ext4",
        "BOARD_VENDORIMAGE_FILE_SYSTEM_TYPE := ext4",
        "TARGET_COPY_OUT_VENDOR             := vendor",
    ]
    if dynamic:
        lines += [
            "",
            "# Dynamic Partitions",
            "BOARD_BUILD_SUPER_IMAGE_BY_DEFAULT    := true",
            f"BOARD_SUPER_PARTITION_SIZE             := {super_sz}",
            "BOARD_SUPER_PARTITION_GROUPS           := unisoc_dynamic_partitions",
            f"BOARD_UNISOC_DYNAMIC_PARTITIONS_SIZE   := {super_sz - 4194304}",
            "BOARD_UNISOC_DYNAMIC_PARTITIONS_PARTITION_LIST := system vendor product",
        ]
    if avb:
        lines += [
            "",
            "# AVB",
            "BOARD_AVB_ENABLE                   := true",
            "BOARD_AVB_MAKE_VBMETA_IMAGE_ARGS   += --flags 3",
        ]
    lines += [
        "",
        "# Recovery",
        "TARGET_RECOVERY_PIXEL_FORMAT       := RGBX_8888",
        "BOARD_HAS_LARGE_FILESYSTEM         := true",
        "TARGET_USERIMAGES_USE_EXT4         := true",
        f"TARGET_USERIMAGES_USE_F2FS         := {'true' if f2fs else 'false'}",
        "",
        "# Treble",
        "BOARD_VNDK_VERSION                 := current",
        "",
        "# SELinux",
        f"BOARD_SEPOLICY_DIRS                += device/$(PRODUCT_BRAND)/{codename}/sepolicy/vendor",
    ]

    (root / "BoardConfig.mk").parent.mkdir(parents=True, exist_ok=True)
    (root / "BoardConfig.mk").write_text("\n".join(lines) + "\n")
    ok(root / "BoardConfig.mk")

def gen_device_mk(root: Path, ctx: dict):
    codename = ctx["codename"]
    platform = ctx["soc_info"]["platform"]
    ab       = ctx.get("ab_update", False)

    ab_packages = ""
    if ab:
        ab_packages = """
        # A/B OTA
        PRODUCT_PACKAGES += \\
            update_engine \\
            update_verifier \\
            update_engine_sideload
        """

    write(root / "device.mk", f"""\
        DEVICE_PACKAGE_OVERLAYS += device/$(PRODUCT_BRAND)/{codename}/overlay

        $(call inherit-product, $(SRC_TARGET_DIR)/product/languages_full.mk)
        $(call inherit-product, $(SRC_TARGET_DIR)/product/treble_common.mk)

        # Audio
        PRODUCT_PACKAGES += \\
            android.hardware.audio@2.0-impl \\
            android.hardware.audio.effect@2.0-impl \\
            audio.primary.{platform}

        # Bluetooth
        PRODUCT_PACKAGES += \\
            android.hardware.bluetooth@1.0-impl \\
            android.hardware.bluetooth@1.0-service

        # Camera
        PRODUCT_PACKAGES += \\
            android.hardware.camera.provider@2.4-impl \\
            android.hardware.camera.provider@2.4-service

        # Display / Gralloc
        PRODUCT_PACKAGES += \\
            android.hardware.graphics.allocator@2.0-impl \\
            android.hardware.graphics.allocator@2.0-service \\
            android.hardware.graphics.mapper@2.0-impl

        # Gatekeeper / Keymaster
        PRODUCT_PACKAGES += \\
            android.hardware.gatekeeper@1.0-impl \\
            android.hardware.gatekeeper@1.0-service \\
            android.hardware.keymaster@3.0-impl \\
            android.hardware.keymaster@3.0-service

        # Wi-Fi
        PRODUCT_PACKAGES += \\
            android.hardware.wifi@1.0-service \\
            wpa_supplicant \\
            hostapd
        {ab_packages}
        # Init scripts
        PRODUCT_COPY_FILES += \\
            $(LOCAL_PATH)/rootdir/etc/init.{platform}.rc:$(TARGET_COPY_OUT_VENDOR)/etc/init/init.{platform}.rc \\
            $(LOCAL_PATH)/rootdir/etc/init.{platform}.usb.rc:$(TARGET_COPY_OUT_VENDOR)/etc/init/init.{platform}.usb.rc \\
            $(LOCAL_PATH)/rootdir/etc/fstab.{platform}:$(TARGET_COPY_OUT_VENDOR)/etc/fstab.{platform}

        # Permissões
        PRODUCT_COPY_FILES += \\
            frameworks/native/data/etc/android.hardware.bluetooth.xml:$(TARGET_COPY_OUT_VENDOR)/etc/permissions/android.hardware.bluetooth.xml \\
            frameworks/native/data/etc/android.hardware.bluetooth_le.xml:$(TARGET_COPY_OUT_VENDOR)/etc/permissions/android.hardware.bluetooth_le.xml \\
            frameworks/native/data/etc/android.hardware.camera.xml:$(TARGET_COPY_OUT_VENDOR)/etc/permissions/android.hardware.camera.xml \\
            frameworks/native/data/etc/android.hardware.wifi.xml:$(TARGET_COPY_OUT_VENDOR)/etc/permissions/android.hardware.wifi.xml \\
            frameworks/native/data/etc/android.hardware.touchscreen.multitouch.jazzhand.xml:$(TARGET_COPY_OUT_VENDOR)/etc/permissions/android.hardware.touchscreen.multitouch.jazzhand.xml \\
            frameworks/native/data/etc/android.software.verified_boot.xml:$(TARGET_COPY_OUT_VENDOR)/etc/permissions/android.software.verified_boot.xml

        PRODUCT_PROPERTY_OVERRIDES += \\
            ro.vendor.build.security_patch=2023-01-01 \\
            persist.sys.usb.config=mtp,adb \\
            ro.sf.lcd_density=320
    """)

def gen_aosp_mk(root: Path, ctx: dict):
    oem      = ctx["oem"]
    codename = ctx["codename"]
    model    = ctx["model"]
    write(root / f"aosp_{codename}.mk", f"""\
        $(call inherit-product, $(SRC_TARGET_DIR)/product/aosp_base_telephony.mk)
        $(call inherit-product, device/{oem}/{codename}/device.mk)

        PRODUCT_NAME         := aosp_{codename}
        PRODUCT_DEVICE       := {codename}
        PRODUCT_BRAND        := {oem.capitalize()}
        PRODUCT_MODEL        := {model}
        PRODUCT_MANUFACTURER := {oem.capitalize()}

        PRODUCT_GMS_CLIENTID_BASE := android-{oem.lower()}
    """)

def gen_init_rc(root: Path, platform: str):
    rc_dir = root / "rootdir" / "etc"
    write(rc_dir / f"init.{platform}.rc", f"""\
        import /vendor/etc/init/init.{platform}.usb.rc

        on early-init
            mount debugfs debugfs /sys/kernel/debug
            chmod 0755 /sys/kernel/debug

        on init
            write /proc/sys/vm/swappiness 100
            write /proc/sys/kernel/perf_event_paranoid 1

        on boot
            chown system system /sys/power/state
            chmod 0660 /sys/power/state
            setprop wifi.interface wlan0
            setprop ro.bt.bdaddr_path "/data/vendor/bluetooth/bdaddr"

        on post-fs-data
            mkdir /data/vendor 0771 system system
            mkdir /data/vendor/bluetooth 0770 bluetooth bluetooth

        service wcnd /vendor/bin/wcnd
            class main
            user wifi
            group wifi inet net_admin net_raw
            disabled
            oneshot

        service sprd_bp_monitor /vendor/bin/sprd_bpmon
            class core
            user root
            group root
            seclabel u:r:sprd_bpmon:s0
    """)
    write(rc_dir / f"init.{platform}.usb.rc", """\
        on property:sys.usb.config=mtp,adb && property:sys.usb.configfs=0
            write /sys/class/android_usb/android0/enable 0
            write /sys/class/android_usb/android0/idVendor 1782
            write /sys/class/android_usb/android0/idProduct 4D05
            write /sys/class/android_usb/android0/functions mtp,adb
            write /sys/class/android_usb/android0/enable 1
            start adbd
    """)

def gen_fstab(root: Path, ctx: dict):
    platform  = ctx["soc_info"]["platform"]
    fstab_raw = ctx.get("fstab_raw", "")
    ab        = ctx.get("ab_update", False)

    if fstab_raw.strip():
        # Usar o fstab real coletado do dispositivo/ROM
        out = root / "rootdir" / "etc" / f"fstab.{platform}"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(f"# fstab extraído automaticamente\n{fstab_raw}\n")
        ok(out)
    else:
        # Gerar fstab genérico para Unisoc
        write(root / "rootdir" / "etc" / f"fstab.{platform}", f"""\
            # fstab.{platform} — gerado automaticamente
            # Ajuste o caminho do bloco conforme o dispositivo real
            /dev/block/platform/soc/soc:ap-ahb/20600000.sdio/by-name/system     /system     ext4    ro,barrier=1    wait,avb=vbmeta,logical,first_stage_mount
            /dev/block/platform/soc/soc:ap-ahb/20600000.sdio/by-name/vendor     /vendor     ext4    ro,barrier=1    wait,avb=vbmeta,logical,first_stage_mount
            /dev/block/platform/soc/soc:ap-ahb/20600000.sdio/by-name/userdata   /data       {'f2fs' if ctx.get('f2fs') else 'ext4'}    nosuid,nodev,noatime    wait,check,fileencryption=aes-256-xts:aes-256-cts,quota
            /dev/block/platform/soc/soc:ap-ahb/20600000.sdio/by-name/cache      /cache      ext4    nosuid,nodev,barrier=1  wait,check
            /dev/block/platform/soc/soc:ap-ahb/20600000.sdio/by-name/boot       /boot       emmc    defaults        defaults
        """)

def gen_sepolicy(root: Path):
    sep = root / "sepolicy" / "vendor"
    mkdir(sep)
    write(sep / "file_contexts", """\
        /vendor/bin/wcnd           u:object_r:wcnd_exec:s0
        /vendor/bin/sprd_bpmon     u:object_r:sprd_bpmon_exec:s0
    """)
    write(sep / "wcnd.te", """\
        type wcnd, domain;
        type wcnd_exec, exec_type, vendor_file_type, file_type;
        init_daemon_domain(wcnd)
        allow wcnd self:capability { net_admin net_raw };
        allow wcnd sysfs_net:dir r_dir_perms;
        allow wcnd sysfs_net:file rw_file_perms;
    """)
    write(sep / "sprd_bpmon.te", """\
        type sprd_bpmon, domain;
        type sprd_bpmon_exec, exec_type, vendor_file_type, file_type;
        init_daemon_domain(sprd_bpmon)
        allow sprd_bpmon self:capability { sys_admin };
    """)

def gen_proprietary_files(root: Path, ctx: dict):
    platform   = ctx["soc_info"]["platform"]
    vendor_libs= ctx.get("vendor_libs", [])

    extra = "\n".join(f"vendor/lib/{l}" for l in vendor_libs[:80]) if vendor_libs else ""

    write(root / "proprietary-files.txt", f"""\
        # Audio
        vendor/lib/libaudioprocess.so
        vendor/lib/libstagefright_sprd_mp3dec.so
        vendor/lib/libstagefright_sprd_aacdec.so

        # Bluetooth
        vendor/bin/wcnd
        vendor/lib/libbt-vendor.so

        # Camera
        vendor/lib/libsprdoem.so
        vendor/lib/libcamera_client.so

        # Graphics
        vendor/lib/hw/gralloc.{platform}.so
        vendor/lib/hw/hwcomposer.{platform}.so
        vendor/lib/egl/libGLES_sprd.so

        # Keymaster / Gatekeeper
        vendor/lib/hw/keystore.{platform}.so
        vendor/lib/hw/gatekeeper.{platform}.so

        # Sensors
        vendor/lib/hw/sensors.{platform}.so

        # Wi-Fi
        vendor/etc/wifi/nvram_net.txt
        vendor/lib/libwcnd.so

        # Coletados automaticamente do dispositivo
        {extra}
    """)

def gen_extract_files(root: Path, ctx: dict):
    oem      = ctx["oem"]
    codename = ctx["codename"]
    lines = [
        "#!/bin/bash",
        f"# extract-files.sh — {codename} ({oem})",
        "set -e",
        "",
        f"DEVICE={codename}",
        f"VENDOR={oem}",
        "",
        '. "$ANDROID_ROOT/vendor/lineage/build/envsetup.sh"',
        "",
        'DEVICE_DIR="$ANDROID_ROOT/device/$VENDOR/$DEVICE"',
        'if [ -z "$1" ]; then SRC=adb; else SRC="$1"; fi',
        "",
        '"$DEVICE_DIR/setup-makefiles.sh"',
        'extract "$DEVICE_DIR/proprietary-files.txt" "$SRC" "$DEVICE" "$VENDOR"',
        'echo "Extração concluída."',
    ]
    out = root / "extract-files.sh"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n")
    out.chmod(0o755)
    ok(out)

def gen_overlay(root: Path):
    ov = root / "overlay" / "frameworks" / "base" / "core" / "res" / "res" / "values"
    mkdir(ov)
    write(ov / "config.xml", """\
        <?xml version="1.0" encoding="utf-8"?>
        <resources>
            <string-array translatable="false" name="networkAttributes">
                <item>wifi,1,1,1,-1,true</item>
                <item>mobile,0,0,0,-1,true</item>
                <item>mobile_mms,2,0,2,300000,true</item>
                <item>mobile_supl,3,0,2,60000,true</item>
                <item>mobile_hipri,5,0,3,60000,true</item>
                <item>mobile_ims,11,0,2,-1,true</item>
            </string-array>
            <integer name="config_screenDensityDpi">320</integer>
        </resources>
    """)

def gen_prebuilt(root: Path, ctx: dict):
    pre = root / "prebuilt"
    mkdir(pre)
    kernel = ctx.get("kernel_path")
    if kernel and Path(kernel).exists():
        dest = pre / "kernel"
        shutil.copy(kernel, dest)
        ok(f"  Kernel copiado: {dest} ({Path(kernel).stat().st_size // 1024} KB)")
    write(pre / "README.md", """\
        # Prebuilt Kernel
        Coloque o kernel compilado (Image.gz) neste diretório com o nome `kernel`.
        Se extraído automaticamente, já estará aqui.
    """)

def gen_context_json(root: Path, ctx: dict):
    """Salva o contexto completo em JSON para auditoria."""
    safe = {k: v for k, v in ctx.items()
            if isinstance(v, (str, int, float, bool, list, dict)) and k != "props"}
    (root / "dtgen_context.json").write_text(
        json.dumps(safe, indent=2, ensure_ascii=False)
    )
    ok(root / "dtgen_context.json")

def gen_readme(root: Path, ctx: dict):
    codename  = ctx["codename"]
    oem       = ctx["oem"]
    model     = ctx["model"]
    soc_id    = ctx["soc_id"]
    info_soc  = ctx["soc_info"]
    source    = ctx.get("source", "desconhecida")
    ab        = "Sim" if ctx.get("ab_update") else "Não"
    avb       = "Sim" if ctx.get("avb")       else "Não"
    dyn       = "Sim" if ctx.get("dynamic_partitions") else "Não"

    write(root / "README.md", f"""\
        # Device Tree — {model} (`{codename}`)

        | Campo             | Valor                        |
        |------------------|------------------------------|
        | Fabricante        | {oem.capitalize()}           |
        | Codename          | `{codename}`                 |
        | Modelo            | {model}                      |
        | SoC               | Unisoc {soc_id.upper()}      |
        | Plataforma        | `{info_soc['platform']}`     |
        | Arquitetura       | `{info_soc['arch']}`         |
        | CPU Variant       | `{info_soc['cpu']}`          |
        | A/B Slots         | {ab}                         |
        | AVB               | {avb}                        |
        | Dynamic Partitions| {dyn}                        |
        | Fonte de dados    | {source}                     |

        ## Como usar

        ```bash
        source build/envsetup.sh
        lunch aosp_{codename}-userdebug
        mka bacon
        ```

        ## Extração de blobs
        ```bash
        ./extract-files.sh           # via ADB
        ./extract-files.sh /rom/dump # via dump local
        ```
    """)

# ─────────────────────────────────────────────────────────────────
# Seletor de fonte interativo
# ─────────────────────────────────────────────────────────────────

def menu_fonte() -> str:
    hdr("Unisoc Device Tree Generator v2")
    print(f"""
  Escolha a fonte de informações do dispositivo:

  {G}[1]{E} fastboot getvar all    — dispositivo em modo fastboot (USB)
  {G}[2]{E} ADB                    — dispositivo ligado com depuração USB ativa
  {G}[3]{E} ROM stock local        — arquivo .pac / .zip / .img baixado
  {G}[4]{E} Manual                 — inserir dados manualmente
    """)
    return ask("Opção", "1")

def collect_manual() -> dict:
    hdr("Modo Manual")
    print("  SoCs disponíveis: " + ", ".join(UNISOC_SOC_MAP.keys()))
    soc_raw  = ask("SoC (ex: sc9863a, t612)", "sc9863a").lower()
    soc_id   = soc_raw if soc_raw in UNISOC_SOC_MAP else "sc9863a"
    soc_info = UNISOC_SOC_MAP[soc_id]
    codename = ask("Codename do dispositivo", "mydevice")
    oem      = ask("OEM / fabricante", "unisoc").lower()
    model    = ask("Modelo completo", "Unisoc Device")
    ab       = ask_yn("Dispositivo A/B (dual slot)?", False)
    avb      = ask_yn("AVB (Verified Boot) ativado?", True)
    dyn      = ask_yn("Dynamic partitions (Android 10+)?", True)
    f2fs     = ask_yn("Userdata em F2FS?", True)
    return {
        "soc_id": soc_id, "soc_info": soc_info,
        "codename": codename, "oem": oem, "model": model,
        "ab_update": ab, "avb": avb, "dynamic_partitions": dyn,
        "f2fs": f2fs, "source": "manual",
    }

def merge_ctx(base: dict, override: dict) -> dict:
    """Mescla dois dicionários de contexto priorizando valores não-vazios."""
    result = dict(base)
    for k, v in override.items():
        if v not in (None, "", {}, []):
            result[k] = v
    return result

def fill_defaults(ctx: dict) -> dict:
    """Preenche campos obrigatórios faltantes interativamente."""
    hdr("Confirmação / Preenchimento de dados")
    if not ctx.get("codename"):
        ctx["codename"] = ask("Codename do dispositivo", "mydevice")
    else:
        ctx["codename"] = ask("Codename", ctx["codename"])

    if not ctx.get("oem"):
        ctx["oem"] = ask("OEM / fabricante", "unisoc").lower()
    else:
        ctx["oem"] = ask("OEM", ctx["oem"]).lower()

    if not ctx.get("model"):
        ctx["model"] = ask("Modelo completo", "Unisoc Device")
    else:
        ctx["model"] = ask("Modelo", ctx["model"])

    if not ctx.get("soc_id"):
        print("  SoCs disponíveis: " + ", ".join(UNISOC_SOC_MAP.keys()))
        soc_raw     = ask("SoC", "sc9863a").lower()
        ctx["soc_id"]   = soc_raw if soc_raw in UNISOC_SOC_MAP else "sc9863a"
        ctx["soc_info"] = UNISOC_SOC_MAP[ctx["soc_id"]]
    else:
        info(f"SoC detectado: {ctx['soc_id'].upper()} → {ctx['soc_info']['platform']}")
        if ask_yn("Alterar SoC?", False):
            soc_raw         = ask("SoC", ctx["soc_id"]).lower()
            ctx["soc_id"]   = soc_raw if soc_raw in UNISOC_SOC_MAP else ctx["soc_id"]
            ctx["soc_info"] = UNISOC_SOC_MAP[ctx["soc_id"]]

    if "ab_update" not in ctx:
        ctx["ab_update"] = ask_yn("Dispositivo A/B?", False)
    if "avb" not in ctx:
        ctx["avb"] = ask_yn("AVB ativado?", True)
    if "dynamic_partitions" not in ctx:
        ctx["dynamic_partitions"] = ask_yn("Dynamic partitions?", True)
    if "f2fs" not in ctx:
        ctx["f2fs"] = ask_yn("Userdata em F2FS?", True)

    return ctx

# ─────────────────────────────────────────────────────────────────
# Construtor do device tree
# ─────────────────────────────────────────────────────────────────

def build_tree(ctx: dict, output: str):
    codename = ctx["codename"]
    oem      = ctx["oem"]
    root     = Path(output) / "device" / oem / codename
    workdir  = Path(output) / ".work"
    mkdir(root)
    mkdir(workdir)

    hdr(f"Gerando device tree → {root}")

    gen_android_mk(root, oem, codename)
    gen_androidproducts_mk(root, codename)
    gen_board_config(root, ctx)
    gen_device_mk(root, ctx)
    gen_aosp_mk(root, ctx)
    gen_init_rc(root, ctx["soc_info"]["platform"])
    gen_fstab(root, ctx)
    gen_sepolicy(root)
    gen_proprietary_files(root, ctx)
    gen_extract_files(root, ctx)
    gen_overlay(root)
    gen_prebuilt(root, ctx)
    gen_context_json(root, ctx)
    gen_readme(root, ctx)

    print(f"""
{G}{B}✅ Device tree gerado com sucesso!{E}
   Pasta : {root.resolve()}

   Próximos passos:
   1. Revise BoardConfig.mk (caminhos de bloco, tamanhos de partição)
   2. Coloque o kernel em prebuilt/kernel (se não foi extraído automaticamente)
   3. Execute ./extract-files.sh para coletar blobs proprietários
   4. lunch aosp_{codename}-userdebug && mka bacon
""")

# ─────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Unisoc Device Tree Generator v2",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""
          Exemplos:
            python3 unisoc_dtgen.py                           # menu interativo
            python3 unisoc_dtgen.py --fonte fastboot          # direto via fastboot
            python3 unisoc_dtgen.py --fonte adb               # direto via ADB
            python3 unisoc_dtgen.py --fonte rom --rom SC9863A.pac
            python3 unisoc_dtgen.py --fonte manual --oem itel --codename itel_a70
        """)
    )
    parser.add_argument("--fonte",    choices=["fastboot","adb","rom","manual"],
                        help="Fonte de dados (pula o menu)")
    parser.add_argument("--rom",      help="Caminho para ROM stock (.pac/.zip/.img/pasta)")
    parser.add_argument("--output",   default="./output", help="Pasta de saída")
    parser.add_argument("--oem",      help="OEM (sobrescreve detecção)")
    parser.add_argument("--codename", help="Codename (sobrescreve detecção)")
    parser.add_argument("--model",    help="Modelo (sobrescreve detecção)")
    args = parser.parse_args()

    ctx = {}

    fonte = args.fonte
    if not fonte:
        op = menu_fonte()
        fonte = {"1": "fastboot", "2": "adb", "3": "rom", "4": "manual"}.get(op, "manual")

    workdir = Path(args.output) / ".work"
    mkdir(workdir)

    if fonte == "fastboot":
        vars_ = fastboot_getvar_all()
        if vars_:
            fb_ctx = info_from_fastboot(vars_)
            ctx    = merge_ctx(ctx, fb_ctx)
            ctx["source"] = "fastboot"
        else:
            warn("fastboot não retornou dados. Complementando manualmente.")
            ctx["source"] = "fastboot+manual"

    elif fonte == "adb":
        adb_ctx = collect_from_adb(workdir)
        ctx     = merge_ctx(ctx, adb_ctx)
        ctx["source"] = "adb"
        if "dynamic_partitions" not in ctx:
            fstab_info = parse_fstab(ctx.get("fstab_raw", ""))
            ctx.update(fstab_info)

    elif fonte == "rom":
        rom_path_str = args.rom or ask("Caminho para ROM stock (.pac/.zip/.img/pasta)", "")
        if not rom_path_str:
            err("Caminho da ROM não informado.")
            sys.exit(1)
        rom_path = Path(rom_path_str)
        if not rom_path.exists():
            err(f"Arquivo não encontrado: {rom_path}")
            sys.exit(1)
        rom_ctx = collect_from_rom(rom_path, workdir)
        ctx     = merge_ctx(ctx, rom_ctx)
        ctx["source"] = f"rom:{rom_path.name}"
        if "dynamic_partitions" not in ctx:
            fstab_info = parse_fstab(ctx.get("fstab_raw", ""))
            ctx.update(fstab_info)

    elif fonte == "manual":
        ctx = collect_manual()

    # Sobrescrever com args CLI se fornecidos
    if args.oem:      ctx["oem"]      = args.oem.lower()
    if args.codename: ctx["codename"] = args.codename
    if args.model:    ctx["model"]    = args.model

    # Preencher lacunas
    ctx = fill_defaults(ctx)

    # Gerar árvore
    build_tree(ctx, args.output)


if __name__ == "__main__":
    main()
