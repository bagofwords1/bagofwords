"""Generate a synthetic QVD and measure one resumable conversion on macOS/Linux."""
import resource
import subprocess
import sys
import tempfile
from pathlib import Path

rows, columns = 65536, 48
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    source = root / "wide.qvd"
    symbols = b"".join(f"\x04label-{i:06d}\0".encode() for i in range(rows))
    fields = "".join(
        f"<QvdFieldHeader><FieldName>field_{i}</FieldName>"
        f"<BitOffset>{16*i}</BitOffset><BitWidth>16</BitWidth><Bias>0</Bias>"
        f"<NoOfSymbols>{rows}</NoOfSymbols><Offset>{len(symbols)*i}</Offset>"
        f"<Length>{len(symbols)}</Length></QvdFieldHeader>"
        for i in range(columns)
    )
    with source.open("wb") as f:
        f.write((
            f"<QvdTableHeader><Fields>{fields}</Fields>"
            f"<RecordByteSize>{2*columns}</RecordByteSize><NoOfRecords>{rows}</NoOfRecords>"
            f"<Offset>{len(symbols)*columns}</Offset><Length>{2*columns*rows}</Length>"
            "</QvdTableHeader>\0"
        ).encode())
        for _ in range(columns):
            f.write(symbols)
        for i in range(rows):
            f.write(i.to_bytes(2, "little") * columns)
    subprocess.run([sys.argv[1], source, root / "out.parquet", "--parts-dir", root / "parts"], check=True)
    rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    mib = rss / (1024**2 if sys.platform == "darwin" else 1024)
    print(f"Peak RSS: {mib:.1f} MiB")
    if mib > 256:
        sys.exit("Exceeded the synthetic fixture's 256 MiB budget")
