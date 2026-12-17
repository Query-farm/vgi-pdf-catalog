"""Install a checksum-pinned local embedding model. Never invoked by a PDF query."""

from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from pdf_catalog_worker.ranking import MODEL

REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
FILES = {
    "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
    "onnx/model.onnx": "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
}


def main() -> None:
    """Fetch the two public MiniLM assets and verify them before installation."""
    MODEL.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        target = MODEL / Path(name).name
        if target.is_file() and sha256(target.read_bytes()).hexdigest() == digest:
            continue
        url = f"https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{REVISION}/{name}"
        with urlopen(url, timeout=120) as response, NamedTemporaryFile(dir=MODEL, delete_on_close=False) as temp:
            data = response.read(100_000_000)
            if sha256(data).hexdigest() != digest:
                raise ValueError(f"Invalid checksum for {name}")
            temp.write(data)
            temp.close()
            Path(temp.name).replace(target)
    print(f"MiniLM installed in {MODEL}")


if __name__ == "__main__":
    main()
