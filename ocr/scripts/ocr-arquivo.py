"""Passa arquivos de verdade pelo contrato v1 e mostra o que o motor leu.

Sobe o serviço em processo, manda cada arquivo como qualquer cliente mandaria,
acompanha o job até o fim e grava o PDF pesquisável e o texto que voltaram.

Uso, de dentro do contêiner do serviço:

    python /app/ocr-arquivo.py /entrada /saida [idioma]

O primeiro argumento pode ser um arquivo ou uma pasta.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, "/app")

import engine  # noqa: E402
import server  # noqa: E402

TIPOS = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
PONTUACAO = ".,;:!?()[]{}\"'«»—–-"
PISTAS = {
    "input_invalid": "o motor nao conseguiu abrir o arquivo. Tente abrir no visualizador: "
    "se ele tambem reclamar, o arquivo esta corrompido.",
    "deadline_exceeded": "passou do OCR_ENGINE_TIMEOUT_SECONDS. Documento muito "
    "grande pede um limite maior.",
    "engine_unavailable": "o ocrmypdf nao esta nesta imagem. Construa com "
    "--build-arg OCR_ENGINE=tesseract.",
    "engine_failed": "o motor quebrou no meio. Vale retentar; se insistir, e bug nosso.",
}
TOKEN = "arquivo-" + uuid.uuid4().hex
BASE = ""
PROVA = os.getenv("OCR_PROVA", "").strip().lower() in {"1", "true", "sim"}
ESCANEAR = PROVA or os.getenv("OCR_ESCANEAR", "").strip().lower() in {"1", "true", "sim"}
FRASE_DA_PROVA = "BIBLIOTECA COMUNISTARIA CENTRAL 2026"


def pdf_com_a_frase(frase: str) -> bytes:
    """PDF de uma pagina so com a frase, para a prova nao depender de fixture."""
    conteudo = f"BT /F1 38 Tf 40 300 Td ({frase}) Tj ET".encode()
    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 900 400] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        b"<< /Length " + str(len(conteudo)).encode() + b" >>\nstream\n" + conteudo + b"\nendstream",
    ]
    saida = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    posicoes = []
    for numero, corpo in enumerate(objetos, 1):
        posicoes.append(len(saida))
        saida.extend(f"{numero} 0 obj\n".encode())
        saida.extend(corpo)
        saida.extend(b"\nendobj\n")
    inicio_xref = len(saida)
    saida.extend(f"xref\n0 {len(posicoes) + 1}\n".encode())
    saida.extend(b"0000000000 65535 f \n")
    for posicao in posicoes:
        saida.extend(f"{posicao:010d} 00000 n \n".encode())
    saida.extend(
        f"trailer\n<< /Size {len(posicoes) + 1} /Root 1 0 R >>\n"
        f"startxref\n{inicio_xref}\n%%EOF\n".encode(),
    )
    return bytes(saida)


def falhar(motivo: str, detalhe: str = "") -> None:
    print(f"\n[FAIL] {motivo}" + (f" — {detalhe}" if detalhe else ""))
    raise SystemExit(1)


def palavras_de(texto: str) -> set[str]:
    return {
        palavra
        for palavra in (p.strip(PONTUACAO).lower() for p in texto.split())
        if palavra
    }


def virar_escaneado(conteudo: bytes, pasta: Path) -> bytes:
    """Rasteriza o PDF para ele virar só imagem, como sai de um scanner."""
    origem = pasta / "digital.pdf"
    destino = pasta / "escaneado.pdf"
    origem.write_bytes(conteudo)
    concluido = subprocess.run(
        [
            "gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
            "-sDEVICE=pdfimage24", "-r300",
            f"-sOutputFile={destino}", str(origem),
        ],
        capture_output=True,
        check=False,
    )
    if concluido.returncode != 0 or not destino.is_file():
        falhar("nao consegui rasterizar o PDF", concluido.stderr.decode()[:200])
    return destino.read_bytes()


def texto_que_ja_existia(caminho: Path, mime: str) -> str:
    if mime != "application/pdf" or shutil.which("pdftotext") is None:
        return ""
    with tempfile.TemporaryDirectory() as pasta:
        destino = Path(pasta) / "antes.txt"
        concluido = subprocess.run(
            ["pdftotext", "-q", str(caminho), str(destino)],
            capture_output=True,
            check=False,
        )
        if concluido.returncode != 0 or not destino.is_file():
            return ""
        return destino.read_text(encoding="utf-8", errors="replace").strip()


def multipart(conteudo: bytes, nome: str, mime: str, opcoes: dict) -> tuple[str, bytes]:
    fronteira = f"arquivo-{uuid.uuid4()}"
    cabecalho = (
        f"--{fronteira}\r\nContent-Disposition: form-data; "
        f'name="document"; filename="{nome}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode()
    meio = (
        f'\r\n--{fronteira}\r\nContent-Disposition: form-data; name="options"\r\n'
        "Content-Type: application/json\r\n\r\n"
    ).encode()
    fim = f"\r\n--{fronteira}--\r\n".encode()
    return f"multipart/form-data; boundary={fronteira}", cabecalho + conteudo + meio + json.dumps(opcoes).encode() + fim


def processar(caminho: Path, saida: Path, idioma: str) -> bool:
    mime = TIPOS.get(caminho.suffix.lower())
    if mime is None:
        print(f"[PULA] {caminho.name}: o contrato v1 nao aceita {caminho.suffix}")
        return False

    conteudo = caminho.read_bytes()
    print(f"\n=== {caminho.name} — {len(conteudo)} bytes, {mime}")

    if len(conteudo) > server.MAX_DOCUMENT_BYTES:
        print(
            f"[PULA] passa do limite de {server.MAX_DOCUMENT_BYTES} bytes. "
            "Suba OCR_MOCK_MAX_DOCUMENT_BYTES se precisar de mais.",
        )
        return False

    antes = texto_que_ja_existia(caminho, mime)

    if ESCANEAR and mime == "application/pdf":
        with tempfile.TemporaryDirectory(prefix="escanear-") as pasta:
            conteudo = virar_escaneado(conteudo, Path(pasta))
        print(
            f"[INFO] rasterizado para {len(conteudo)} bytes de imagem pura, como "
            "sai de um scanner.\n       O texto que voltar so pode ter saido do OCR.",
        )
    elif antes:
        print(
            f"[INFO] ja vinha com {len(antes)} caracteres de texto. O motor usa "
            "--skip-text,\n       entao preserva essa camada e so passa o OCR "
            "nas paginas vazias.\n       Rode com --escanear para forcar o OCR "
            "de verdade neste arquivo.",
        )

    chave = str(uuid.uuid4())
    tipo, corpo = multipart(
        conteudo,
        caminho.name,
        mime,
        {
            "contract_version": "1",
            "mime_type": mime,
            "filename": caminho.name,
            "produce_archive": True,
            "ocr_mode": "AUTO",
            "language": idioma,
            "correlation_id": chave,
            "task_id": chave,
        },
    )

    comeco = time.monotonic()
    try:
        with urllib.request.urlopen(
            urllib.request.Request(
                f"{BASE}/v1/ocr-jobs",
                data=corpo,
                headers={
                    "Authorization": f"Bearer {TOKEN}",
                    "Content-Type": tipo,
                    "Idempotency-Key": chave,
                    "X-Correlation-ID": chave,
                },
            ),
            timeout=900,
        ) as resposta:
            operacao = json.loads(resposta.read())["operation_id"]
    except urllib.error.HTTPError as erro:
        print(f"[FALHA] o contrato recusou com {erro.code}: {erro.read().decode()[:200]}")
        return False

    prazo = time.monotonic() + 900
    voltas = 0
    while True:
        with urllib.request.urlopen(
            urllib.request.Request(
                f"{BASE}/v1/ocr-jobs/{operacao}",
                headers={"Authorization": f"Bearer {TOKEN}"},
            ),
            timeout=60,
        ) as resposta:
            resultado = json.loads(resposta.read())
        voltas += 1
        if resultado["status"] not in {"accepted", "queued", "running"}:
            break
        if time.monotonic() > prazo:
            print("[FALHA] o job nao terminou em 15 minutos")
            return False
        time.sleep(0.5)

    decorrido = time.monotonic() - comeco
    if resultado["status"] != "completed":
        estado = resultado["status"]
        codigo = resultado.get("error_code", "")
        print(f"[FALHA] terminou como {estado}: {codigo}")
        if codigo in PISTAS:
            print(f"        {PISTAS[codigo]}")
        return False

    artefato = resultado["artifacts"][0]
    with urllib.request.urlopen(
        urllib.request.Request(
            f"{BASE}/v1/ocr-jobs/{operacao}/artifacts/{artefato['id']}",
            headers={"Authorization": f"Bearer {TOKEN}"},
        ),
        timeout=300,
    ) as resposta:
        pdf = resposta.read()
        digest = resposta.headers.get("Digest", "")

    sha = hashlib.sha256(pdf).hexdigest()
    if sha != artefato["sha256"] or digest != f"sha-256={sha}":
        print("[FALHA] o PDF que voltou nao bate com o sha256 declarado")
        return False

    texto = resultado["text"]
    destino_pdf = saida / f"{caminho.stem}-ocr.pdf"
    destino_txt = saida / f"{caminho.stem}-ocr.txt"
    destino_pdf.write_bytes(pdf)
    destino_txt.write_text(texto, encoding="utf-8")

    linhas = [linha for linha in texto.splitlines() if linha.strip()]
    print(
        f"[OK] {decorrido:.1f}s, {voltas} consultas, PDF de {len(pdf)} bytes, "
        "sha256 e Digest conferindo",
    )
    print(f"     {len(texto)} caracteres, {len(linhas)} linhas com conteudo")

    completo = True
    if ESCANEAR and antes:
        esperadas = {p for p in palavras_de(antes) if len(p) > 3}
        acertos = esperadas & palavras_de(texto)
        taxa = 100 * len(acertos) / len(esperadas) if esperadas else 0
        completo = acertos == esperadas
        print(
            f"     conferindo com o texto original: {len(acertos)} de "
            f"{len(esperadas)} palavras, {taxa:.1f}%",
        )
        if PROVA and not completo:
            print(f"     faltaram: {sorted(esperadas - acertos)}")

    print("     " + "-" * 62)
    for linha in linhas[:20]:
        print("     " + linha[:62])
    if len(linhas) > 20:
        print(f"     ... mais {len(linhas) - 20} linhas em {destino_txt.name}")
    print("     " + "-" * 62)
    print(f"     saida: {destino_pdf.name} e {destino_txt.name}")
    return completo if PROVA else True


def main() -> None:
    global BASE

    if len(sys.argv) < 3:
        falhar("uso: python ocr-arquivo.py <arquivo-ou-pasta> <pasta-de-saida> [idioma]")

    origem = Path(sys.argv[1])
    saida = Path(sys.argv[2])
    idioma = sys.argv[3] if len(sys.argv) > 3 else "por+eng"

    if PROVA:
        if shutil.which("gs") is None:
            falhar(
                "esta imagem nao tem Ghostscript, entao nem da para gerar a prova",
                "construa com --build-arg OCR_ENGINE=tesseract",
            )
        origem = Path(tempfile.mkdtemp(prefix="prova-")) / "prova.pdf"
        origem.write_bytes(pdf_com_a_frase(FRASE_DA_PROVA))
        idioma = "eng"
        print(f"prova  : documento gerado com a frase {FRASE_DA_PROVA!r}")

    if origem.is_file():
        arquivos = [origem]
    elif origem.is_dir():
        arquivos = sorted(
            caminho
            for caminho in origem.iterdir()
            if caminho.is_file() and not caminho.name.startswith(".")
        )
    else:
        falhar(f"nao achei {origem}")

    if not arquivos:
        falhar(
            "a pasta de entrada esta vazia",
            "jogue um .pdf, .png ou .jpg la dentro e rode de novo",
        )

    print(f"motor  : {engine.nome_do_motor()}")
    print(f"idioma : {idioma}")
    print(f"fila   : {len(arquivos)} arquivo(s)")

    server.TOKEN = TOKEN
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.OCRMockHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{httpd.server_address[1]}"

    saida.mkdir(parents=True, exist_ok=True)
    try:
        passou = sum(processar(caminho, saida, idioma) for caminho in arquivos)
    finally:
        httpd.shutdown()
        httpd.server_close()

    if PROVA:
        if passou == len(arquivos):
            print(f"\n[PASS] {engine.nome_do_motor()} leu a frase da imagem rasterizada")
            return
        print("\n[FAIL] o motor nao recuperou a frase inteira")
        if engine.ENGINE == "mock":
            print("       Esperado: o mock devolve texto fixo e nao le o documento.")
        raise SystemExit(1)

    print(f"\n{passou} de {len(arquivos)} arquivo(s) passaram pelo contrato")
    if passou != len(arquivos):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
