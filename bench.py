"""Synthetic smoke benchmark, not representative of full transcripts."""
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from relay import connect, ingest, search
from test_relay import record

with TemporaryDirectory() as tmp:
    src = Path(tmp) / "demo.jsonl"
    index = Path(tmp) / "local.sqlite"
    with src.open("w") as out:
        out.write('{"type":"session_meta","payload":{"id":"demo"}}\n')
        for n in range(50000):
            out.write(record(f"第{n}次记录，处理保存流程，检查模块 Save_{n}.php 和历史决策。" +
                             ("不要新增开关" if n % 1000 == 0 else "确认测试结果")))
    db = connect(index)
    start = perf_counter()
    count = ingest(db, src)
    print(count, round(perf_counter()-start, 2), "s", round(index.stat().st_size / 1e6, 2), "MB")
    for q in ["开关", "保存", "Save_12345.php"]:
        samples = []
        for i in range(11):
            start = perf_counter()
            hits = list(search(db, q))
            samples.append((perf_counter()-start)*1000)
        print(q, len(hits), round(median(samples), 2), "ms")
    db.close()
