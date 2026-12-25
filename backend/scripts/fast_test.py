"""多进程并行高速 pytest 运行器：
1. 先预热一次按指纹哈希的黄金模板 SQLite 缓存（已缓存时 < 0.05s）；
2. 按文件数均衡分片至 min(4, cpu_count) 个子进程并行执行 pytest；
3. 打印每个分片及总耗时，任意分片失败即以非零退出码返回。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = ROOT / "backend" / "tests"


def main() -> int:
    t0 = time.perf_counter()
    extra_args = sys.argv[1:]
    test_files = sorted(str(p.relative_to(ROOT)) for p in TESTS_DIR.glob("test_*.py"))
    if not test_files:
        print("No test files found.")
        return 1

    # 预热一次黄金缓存（真正触发 session fixture 单线程安全落盘），后续所有并行 worker 直接拷贝
    warmup_file = (
        "backend/tests/test_v14_2_wp14_architecture_guard.py"
        if "backend/tests/test_v14_2_wp14_architecture_guard.py" in test_files
        else test_files[0]
    )
    warm = subprocess.run(
        [sys.executable, "-m", "pytest", warmup_file, "-q"],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if warm.returncode != 0:
        print(f"Warmup run ({warmup_file}) failed, continuing for diagnostics...")

    cpsat_files = [f for f in test_files if "cpsat" in f]
    parallel_files = [f for f in test_files if "cpsat" not in f]

    workers = max(2, min(4, os.cpu_count() or 2, len(parallel_files)))
    # 按文件大小降序贪心负载均衡分片（CP-SAT 限时实求解单独独占 CPU 执行，避免多进程争抢抖动）
    sized = sorted(((Path(ROOT / f).stat().st_size, f) for f in parallel_files), reverse=True)
    buckets: list[list[str]] = [[] for _ in range(workers)]
    loads = [0 for _ in range(workers)]
    for sz, fp in sized:
        idx = loads.index(min(loads))
        buckets[idx].append(fp)
        loads[idx] += sz

    def run_bucket(i: int, files: list[str]) -> tuple[int, int, str, float]:
        tb = time.perf_counter()
        cmd = [sys.executable, "-m", "pytest", *files, "-q", "--tb=short", *extra_args]
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
        dt = time.perf_counter() - tb
        return i, proc.returncode, (proc.stdout + proc.stderr).strip(), dt

    failed = False
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(run_bucket, i, b) for i, b in enumerate(buckets) if b]
        for fut in futs:
            idx, rc, out, dt = fut.result()
            status = "PASS" if rc == 0 else f"FAIL({rc})"
            print(f"\n[Worker {idx + 1}/{workers}] {status} in {dt:.1f}s ({len(buckets[idx])} files)")
            if rc != 0:
                failed = True
                print(out)
            else:
                last_lines = out.splitlines()[-2:]
                print("\n".join(last_lines))

    if cpsat_files:
        _, rc, out, dt = run_bucket(-1, cpsat_files)
        status = "PASS" if rc == 0 else f"FAIL({rc})"
        print(f"\n[CP-SAT Isolated] {status} in {dt:.1f}s ({len(cpsat_files)} files)")
        if rc != 0:
            failed = True
            print(out)
        else:
            last_lines = out.splitlines()[-2:]
            print("\n".join(last_lines))

    total = time.perf_counter() - t0
    print(f"\n=== Parallel Test Suite {'FAILED' if failed else 'PASSED'} in {total:.1f}s ({len(test_files)} files, {workers} workers) ===")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
