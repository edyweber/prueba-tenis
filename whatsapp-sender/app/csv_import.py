"""Lectura tolerante de CSV (codificación y separador autodetectados)."""
import csv
import io

MAX_ROWS = 100_000


class CsvError(ValueError):
    pass


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise CsvError("No se pudo leer la codificación del archivo")


def _detect_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        first_line = sample.splitlines()[0] if sample else ""
        counts = {d: first_line.count(d) for d in (";", ",", "\t", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] > 0 else ","


def parse_csv(data: bytes) -> tuple[list[str], list[dict[str, str]], str]:
    """Devuelve (columnas, filas, separador)."""
    if not data or not data.strip():
        raise CsvError("El archivo está vacío")
    text = _decode(data)
    delimiter = _detect_delimiter(text[:5000])
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise CsvError("El archivo está vacío")

    columns: list[str] = []
    for i, name in enumerate(header):
        name = name.strip() or f"columna_{i + 1}"
        base, n = name, 2
        while name in columns:
            name = f"{base}_{n}"
            n += 1
        columns.append(name)

    rows: list[dict[str, str]] = []
    for values in reader:
        if not any(v.strip() for v in values):
            continue
        row = {col: (values[i].strip() if i < len(values) else "") for i, col in enumerate(columns)}
        rows.append(row)
        if len(rows) > MAX_ROWS:
            raise CsvError(f"El archivo supera el máximo de {MAX_ROWS} filas")
    if not rows:
        raise CsvError("El archivo no tiene filas de datos (solo encabezado)")
    return columns, rows, delimiter
