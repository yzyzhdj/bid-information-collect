#!/usr/bin/env python3
"""
在 rpmdb 损坏 / 无 yum 权限的环境下, 手动安装 Chromium 运行时共享库。

原理:
  1. 从 CentOS 7 官方镜像下载 primary.xml.gz 仓库元数据
  2. 解析出目标包的 x86_64 rpm 真实路径
  3. 用 rpm2cpio 把 rpm 转成 cpio 流, 由本脚本解析 cpio (newc 格式) 解包
     —— 完全不经过 rpm 数据库, 因此 rpmdb 损坏也不影响
  4. 收集 .so 到 <PROJECT_DIR>/chromium-libs/
  5. 通过 .env 里的 LD_LIBRARY_PATH 让 Chromium 找到这些库

依赖:
  - rpm2cpio (rpm 自带; rpmdb 损坏不影响它, 它只读包文件)
  - python3 (用 venv 里的即可)

用法:
  python3 install_chromium_libs_manual.py
"""
import gzip
import io
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import urllib.request

PROJECT_DIR = os.environ.get("PROJECT_DIR", "/www/wwwroot/biaoxunmanage.pandaorder.cn")
LIB_DIR = os.path.join(PROJECT_DIR, "chromium-libs")
WORK_DIR = os.environ.get("CHROMIUM_LIBS_WORKDIR", "/tmp/chromium-libs-rpm")
REPO_BASE = os.environ.get(
    "CENTOS7_REPO_BASE", "https://mirrors.aliyun.com/centos/7/os/x86_64"
)

# 需要的共享库对应的 CentOS 7 包名
# 依据 chromium 110 二进制 ELF DT_NEEDED 实测清单
PKGS = [
    "atk", "at-spi2-core", "at-spi2-atk", "libxkbcommon", "pango",
    "libXcomposite", "libXrandr", "libXdamage", "libXext", "libXfixes",
    "libX11", "libxcb", "libdrm", "mesa-libgbm", "alsa-lib", "cairo",
    "expat", "nss", "nspr", "cups-libs", "glib2", "dbus-libs",
]


def log(msg):
    print(msg, flush=True)


def download(url, dest):
    log("    下载 %s" % url)
    with urllib.request.urlopen(url, timeout=180) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    return dest


def fetch_metadata():
    """下载 primary.xml.gz 并返回解压后的 xml 文本"""
    meta_gz = os.path.join(WORK_DIR, "primary.xml.gz")
    if os.path.exists(meta_gz) and os.path.getsize(meta_gz) > 100000:
        log("[1/5] 复用已有元数据")
        with gzip.open(meta_gz, "rb") as f:
            return f.read().decode("utf-8", "replace")

    log("[1/5] 获取仓库元数据...")
    repomd = os.path.join(WORK_DIR, "repomd.xml")
    download(REPO_BASE + "/repodata/repomd.xml", repomd)
    with open(repomd, "r", encoding="utf-8", errors="replace") as f:
        xml = f.read()
    m = re.search(r'type="primary".*?href="([^"]*primary\.xml\.gz)"', xml, re.S)
    if not m:
        raise RuntimeError("无法从 repomd.xml 解析 primary 元数据路径")
    rel = m.group(1)
    log("    primary: %s" % rel)
    download(REPO_BASE + "/" + rel, meta_gz)
    with gzip.open(meta_gz, "rb") as f:
        return f.read().decode("utf-8", "replace")


def resolve_packages(xml):
    """从 primary.xml 中解析出每个包名对应的 x86_64 rpm 路径

    注意: 同一包名在 primary.xml 中有多个条目(i686/x86_64/noarch),
    且 <name> 可能出现在 format 子元素里, 不能用 find 反查包级 name。
    这里遍历所有 <package> 块, 取块内第一个 <name> 作为包名。
    """
    log("[2/5] 解析包路径...")
    want = set(PKGS)
    found = {}
    for m in re.finditer(r"<package\b.*?</package>", xml, re.S):
        blk = m.group(0)
        nm = re.search(r"<name>([^<]+)</name>", blk)
        if not nm:
            continue
        name = nm.group(1).strip()
        if name not in want or name in found:
            continue
        if "<arch>x86_64</arch>" not in blk:
            continue
        loc = re.search(r'<location href="([^"]+)"', blk)
        if not loc:
            continue
        found[name] = loc.group(1)

    resolved = []
    for pkg in PKGS:
        if pkg in found:
            resolved.append((pkg, found[pkg]))
            log("    OK  %s -> %s" % (pkg, found[pkg]))
        else:
            log("    --  %s (元数据中未找到 x86_64 版本)" % pkg)
    return resolved


def _decompress_payload(data):
    """rpm payload 可能是 gzip / xz / zstd / 未压缩, 这里自动探测解压"""
    if data[:2] == b"\x1f\x8b":
        return gzip.decompress(data)
    if data[:6] == b"\xfd7zXZ\x00":
        import lzma
        return lzma.decompress(data)
    if data[:4] == b"\x28\xb5\x2f\xfd":
        try:
            import zstandard
            return zstandard.ZstdDecompressor().decompress(data)
        except Exception:
            return data
    return data


def extract_cpio_newc(data, dest_root):
    """解析 cpio newc 格式归档并解包到 dest_root"""
    pos = 0
    count = 0
    while pos + 110 <= len(data):
        if data[pos:pos + 6] != b"070701":
            # 跳过 padding
            nxt = data.find(b"070701", pos + 1)
            if nxt < 0:
                break
            pos = nxt
            continue
        try:
            namesize = int(data[pos + 94:pos + 102], 16)
            filesize = int(data[pos + 54:pos + 62], 16)
            mode = int(data[pos + 14:pos + 22], 16)
        except ValueError:
            break
        name_start = pos + 110
        name = data[name_start:name_start + namesize - 1].decode("utf-8", "replace")
        # header 之后是文件内容, 之后 4 字节对齐
        data_start = name_start + namesize
        data_start += (4 - data_start % 4) % 4
        content = data[data_start:data_start + filesize]
        next_pos = data_start + filesize
        next_pos += (4 - next_pos % 4) % 4

        if name == "TRAILER!!!":
            break
        # cpio 里路径以 "./" 开头是正常的 (如 ./usr/lib64/libfoo.so),
        # 只有 "." 和 ".." 这两个特殊项需要跳过
        norm = name.lstrip("./")
        if norm in ("", ".", ".."):
            pos = next_pos
            continue
        target = os.path.join(dest_root, norm)
        ftype = mode & 0o170000
        try:
            if ftype == 0o040000:  # dir
                os.makedirs(target, exist_ok=True)
            elif ftype == 0o120000:  # symlink
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if os.path.lexists(target):
                    os.remove(target)
                os.symlink(content.decode("utf-8", "replace"), target)
            elif ftype == 0o100000:  # regular
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as f:
                    f.write(content)
                os.chmod(target, mode & 0o7777)
                count += 1
        except OSError:
            pass
        pos = next_pos
    return count


def _rpm_payload(data):
    """从 rpm 文件中定位 payload 段 (rpm = lead + signature header + header + payload)

    rpm header 结构在不同版本间差异较大, 这里改用经验扫描:
    依次尝试所有压缩流起点 (gzip/xz/zstd), 解压后校验是否以 cpio magic 开头。
    rpm2cpio 不可用时才走这里。
    """
    for magic in (b"\x1f\x8b\x08", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd"):
        start = 0
        while True:
            idx = data.find(magic, start)
            if idx < 0:
                break
            try:
                plain = _decompress_payload(data[idx:])
                if plain[:6] == b"070701":
                    return plain
            except Exception:
                pass
            start = idx + 1
    return None


def extract_rpm(rpm_path, dest_root):
    """解包 rpm: 优先用 rpm2cpio, 不可用则用内置解析"""
    if shutil.which("rpm2cpio"):
        proc = subprocess.Popen(
            ["rpm2cpio", rpm_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out, _err = proc.communicate()
        if out:
            return extract_cpio_newc(out, dest_root)
    with open(rpm_path, "rb") as f:
        raw = f.read()
    payload = _rpm_payload(raw)
    if payload is None:
        return 0
    return extract_cpio_newc(payload, dest_root)


def main():
    log("=" * 60)
    log("手动安装 Chromium 共享库 (绕过 rpmdb)")
    log("  项目目录 : %s" % PROJECT_DIR)
    log("  库目录   : %s" % LIB_DIR)
    log("=" * 60)

    if not shutil.which("rpm2cpio"):
        log("提示: 未找到 rpm2cpio, 将使用内置解析器解包 rpm")

    os.makedirs(LIB_DIR, exist_ok=True)
    os.makedirs(WORK_DIR, exist_ok=True)

    xml = fetch_metadata()
    resolved = resolve_packages(xml)
    if not resolved:
        log("未能解析出任何包路径, 终止")
        return 1

    log("[3/5] 下载并解包...")
    ok, failed = 0, 0
    for pkg, rel in resolved:
        fname = os.path.basename(rel)
        rp = os.path.join(WORK_DIR, fname)
        try:
            download(REPO_BASE + "/" + rel, rp)
            n = extract_rpm(rp, WORK_DIR)
            log("    %-20s 解包 %d 个文件" % (pkg, n))
            ok += 1
        except Exception as e:
            log("    %-20s 失败: %s" % (pkg, e))
            failed += 1
        finally:
            if os.path.exists(rp):
                os.remove(rp)
    log("    完成: %d 成功, %d 失败" % (ok, failed))

    log("[4/5] 收集共享库到 %s ..." % LIB_DIR)
    count = 0
    for dirpath, _dirs, files in os.walk(WORK_DIR):
        for fn in files:
            if ".so" not in fn:
                continue
            src = os.path.join(dirpath, fn)
            dst = os.path.join(LIB_DIR, fn)
            try:
                if os.path.islink(src):
                    if os.path.lexists(dst):
                        os.remove(dst)
                    os.symlink(os.readlink(src), dst)
                else:
                    shutil.copy2(src, dst)
                os.chmod(dst, 0o755)
                count += 1
            except OSError:
                pass
    log("    共收集 %d 个 so 文件" % count)

    log("")
    log("=" * 60)
    log("安装完成")
    log("")
    log("在 %s/.env 中追加或修改:" % PROJECT_DIR)
    log("  LD_LIBRARY_PATH=%s" % LIB_DIR)
    log("")
    log("然后重启服务: systemctl restart bid-collector")
    log("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
