use std::cell::Cell;
use std::env;
use std::fs::File;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::rc::Rc;
use std::sync::Arc;
use std::time::{Instant, UNIX_EPOCH};

use arrow::array::{
    ArrayRef, Date32Builder, Float64Builder, Int64Builder, StringBuilder,
    Time64MicrosecondBuilder, TimestampMicrosecondBuilder,
};
use arrow::datatypes::{DataType, Field, Schema, TimeUnit};
use arrow::record_batch::RecordBatch;
use parquet::arrow::{parquet_to_arrow_schema, ArrowWriter};
use parquet::basic::Compression;
use parquet::column::writer::ColumnCloseResult;
use parquet::file::metadata::{KeyValue, PageIndexPolicy, ParquetMetaDataReader};
use parquet::file::properties::WriterProperties;
use parquet::file::writer::SerializedFileWriter;

use qvd::{open_qvd_stream, QvdChunk, QvdStreamReader, QvdSymbol, QvdValue};

const CHUNK_ROWS: usize = 65_536;

// QlikView (like Excel) counts days from 1899-12-30. Arrow's Date32/Timestamp
// count from the Unix epoch (1970-01-01). The two epochs are exactly 25569 days
// apart. Qlik uses the correct 1899-12-30 origin and does NOT inherit Excel's
// fictional-1900-leap-year bug, so this flat offset is right for every Qlik date.
const QLIK_EPOCH_OFFSET_DAYS: f64 = 25_569.0;
const SECS_PER_DAY: f64 = 86_400.0;
const MICROS_PER_SEC: f64 = 1_000_000.0;
const MICROS_PER_DAY: i64 = 86_400 * 1_000_000;

#[derive(Clone, Copy)]
enum ColType {
    Date,
    Timestamp,
    Time,
    Int,
    Double,
    Text,
}

fn infer_col_type(symbols: &[QvdSymbol]) -> ColType {
    if symbols.is_empty() {
        return ColType::Text;
    }
    let mut all_int = true;
    let mut all_numeric = true;
    for sym in symbols {
        match sym {
            QvdSymbol::Int(_) | QvdSymbol::DualInt(_, _) => {}
            QvdSymbol::Double(_) | QvdSymbol::DualDouble(_, _) => all_int = false,
            QvdSymbol::Text(_) => {
                all_numeric = false;
                break;
            }
        }
    }
    if !all_numeric {
        ColType::Text
    } else if all_int {
        ColType::Int
    } else {
        ColType::Double
    }
}

/// Decide a column's output type. Qlik dates/times are "dual" values whose
/// numeric leg is a serial number (days, or fraction of a day for time-of-day)
/// — `infer_col_type` alone would bucket them as Int/Double and emit the raw
/// serial. So we first consult the header's semantic hints (`tags` such as
/// `$timestamp`/`$date`/`$time`, then the NumberFormat `Type`) and only treat a
/// column as temporal when its symbol table is actually all-numeric. Anything
/// else falls back to the symbol-based inference.
fn classify(tags: &[String], format_type: &str, symbols: &[QvdSymbol]) -> ColType {
    let numeric = !symbols.is_empty()
        && symbols.iter().all(|s| !matches!(s, QvdSymbol::Text(_)));
    if numeric {
        let has_tag = |t: &str| tags.iter().any(|x| x == t);
        // Precedence: timestamp (date+time) → time-of-day → date.
        if has_tag("$timestamp") || format_type.eq_ignore_ascii_case("TIMESTAMP") {
            return ColType::Timestamp;
        }
        if has_tag("$time") || format_type.eq_ignore_ascii_case("TIME") {
            return ColType::Time;
        }
        if has_tag("$date") || format_type.eq_ignore_ascii_case("DATE") {
            return ColType::Date;
        }
    }
    infer_col_type(symbols)
}

/// Qlik serial (days since 1899-12-30) → Arrow Date32 (days since 1970-01-01).
fn serial_to_date32(serial: f64) -> i32 {
    (serial - QLIK_EPOCH_OFFSET_DAYS).round() as i32
}

/// Qlik serial → Arrow Timestamp microseconds (since 1970-01-01, no timezone).
fn serial_to_micros(serial: f64) -> i64 {
    ((serial - QLIK_EPOCH_OFFSET_DAYS) * SECS_PER_DAY * MICROS_PER_SEC).round() as i64
}

/// Qlik time-of-day (fraction of a day) → Arrow Time64 microseconds since
/// midnight. Keep only the fractional part so a stray date component can't push
/// the value out of the valid [0, 86_400_000_000) range.
fn serial_to_time_micros(serial: f64) -> i64 {
    let frac = serial - serial.floor();
    let micros = (frac * SECS_PER_DAY * MICROS_PER_SEC).round() as i64;
    micros.clamp(0, MICROS_PER_DAY - 1)
}

fn usage(prog: &str) -> ExitCode {
    eprintln!(
        "usage: {prog} <input.qvd> <output.parquet> [--max-rows <n>] [--parts-dir <dir> [--part-bytes <n>]]\n\
         \n\
         Without --parts-dir the QVD is converted in one pass. With it, rows are\n\
         first written as resumable parts of about --part-bytes each (default\n\
         {DEFAULT_PART_BYTES}) into <dir>, which a later run with the same\n\
         arguments resumes from; the parts are then spliced into <output.parquet>.\n\
         --max-rows keeps only the first <n> rows of the QVD (n >= 1)."
    );
    ExitCode::from(2)
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    let prog = args.first().map(String::as_str).unwrap_or("qvd2parquet");
    let mut positional: Vec<&str> = Vec::new();
    let mut parts_dir: Option<PathBuf> = None;
    let mut part_bytes: u64 = DEFAULT_PART_BYTES;
    let mut max_rows: Option<usize> = None;
    let mut it = args.iter().skip(1);
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "--parts-dir" => match it.next() {
                Some(v) => parts_dir = Some(PathBuf::from(v)),
                None => return usage(prog),
            },
            "--part-bytes" => match it.next().and_then(|v| v.parse::<u64>().ok()) {
                Some(v) if v > 0 => part_bytes = v,
                _ => return usage(prog),
            },
            "--max-rows" => match it.next().and_then(|v| v.parse::<usize>().ok()) {
                Some(v) if v > 0 => max_rows = Some(v),
                _ => return usage(prog),
            },
            other if other.starts_with("--") => return usage(prog),
            other => positional.push(other),
        }
    }
    if positional.len() != 2 {
        return usage(prog);
    }
    let (input, output) = (positional[0], positional[1]);

    let result = match &parts_dir {
        None => run(input, output, max_rows),
        Some(dir) => run_resumable(input, output, dir, part_bytes, max_rows),
    };
    match result {
        Ok(rows) => {
            eprintln!("qvd2parquet: wrote {} rows to {}", rows, output);
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("qvd2parquet: error: {}", e);
            ExitCode::from(1)
        }
    }
}

type BoxResult<T> = Result<T, Box<dyn std::error::Error>>;

/// Arrow schema and per-column conversion for an opened QVD.
fn plan_columns<R: Read + Seek + BufRead>(
    reader: &QvdStreamReader<R>,
) -> (Vec<ColType>, Arc<Schema>) {
    let col_types: Vec<ColType> = reader
        .header
        .fields
        .iter()
        .enumerate()
        .map(|(i, f)| classify(&f.tags, &f.number_format.format_type, &reader.symbols[i]))
        .collect();

    let fields: Vec<Field> = reader
        .header
        .fields
        .iter()
        .enumerate()
        .map(|(i, f)| {
            let dt = match col_types[i] {
                ColType::Date => DataType::Date32,
                ColType::Timestamp => DataType::Timestamp(TimeUnit::Microsecond, None),
                ColType::Time => DataType::Time64(TimeUnit::Microsecond),
                ColType::Int => DataType::Int64,
                ColType::Double => DataType::Float64,
                ColType::Text => DataType::Utf8,
            };
            Field::new(&f.field_name, dt, true)
        })
        .collect();
    (col_types, Arc::new(Schema::new(fields)))
}

/// One decoded QVD chunk as an Arrow batch.
fn chunk_to_batch(
    chunk: &QvdChunk,
    col_types: &[ColType],
    schema: &Arc<Schema>,
) -> BoxResult<RecordBatch> {
    let n_rows = chunk.num_rows;
    let mut arrays: Vec<ArrayRef> = Vec::with_capacity(col_types.len());
    for (col_idx, ct) in col_types.iter().enumerate() {
        let col = &chunk.columns[col_idx];
        let arr: ArrayRef = match ct {
            ColType::Date => {
                let mut b = Date32Builder::with_capacity(n_rows);
                for v in col {
                    match v {
                        QvdValue::Null => b.append_null(),
                        QvdValue::Symbol(s) => match s.as_f64() {
                            Some(f) if f.is_finite() => b.append_value(serial_to_date32(f)),
                            _ => b.append_null(),
                        },
                    }
                }
                Arc::new(b.finish())
            }
            ColType::Timestamp => {
                let mut b = TimestampMicrosecondBuilder::with_capacity(n_rows);
                for v in col {
                    match v {
                        QvdValue::Null => b.append_null(),
                        QvdValue::Symbol(s) => match s.as_f64() {
                            Some(f) if f.is_finite() => b.append_value(serial_to_micros(f)),
                            _ => b.append_null(),
                        },
                    }
                }
                Arc::new(b.finish())
            }
            ColType::Time => {
                let mut b = Time64MicrosecondBuilder::with_capacity(n_rows);
                for v in col {
                    match v {
                        QvdValue::Null => b.append_null(),
                        QvdValue::Symbol(s) => match s.as_f64() {
                            Some(f) if f.is_finite() => b.append_value(serial_to_time_micros(f)),
                            _ => b.append_null(),
                        },
                    }
                }
                Arc::new(b.finish())
            }
            ColType::Int => {
                let mut b = Int64Builder::with_capacity(n_rows);
                for v in col {
                    match v {
                        QvdValue::Null => b.append_null(),
                        QvdValue::Symbol(QvdSymbol::Int(i)) => b.append_value(*i as i64),
                        QvdValue::Symbol(QvdSymbol::DualInt(i, _)) => b.append_value(*i as i64),
                        QvdValue::Symbol(_) => b.append_null(),
                    }
                }
                Arc::new(b.finish())
            }
            ColType::Double => {
                let mut b = Float64Builder::with_capacity(n_rows);
                for v in col {
                    match v {
                        QvdValue::Null => b.append_null(),
                        QvdValue::Symbol(s) => match s.as_f64() {
                            Some(f) => b.append_value(f),
                            None => b.append_null(),
                        },
                    }
                }
                Arc::new(b.finish())
            }
            ColType::Text => {
                let mut b = StringBuilder::with_capacity(n_rows, n_rows * 16);
                for v in col {
                    match v {
                        QvdValue::Null => b.append_null(),
                        QvdValue::Symbol(s) => b.append_value(s.to_string_repr()),
                    }
                }
                Arc::new(b.finish())
            }
        };
        arrays.push(arr);
    }
    Ok(RecordBatch::try_new(schema.clone(), arrays)?)
}

fn writer_props(key_value: Option<Vec<KeyValue>>) -> WriterProperties {
    WriterProperties::builder()
        .set_compression(Compression::SNAPPY)
        .set_key_value_metadata(key_value)
        .build()
}

/// The rows a conversion keeps: the first `max_rows` of the file's
/// `total_rows`, or all of them without a cap.
fn row_limit(total_rows: usize, max_rows: Option<usize>) -> usize {
    max_rows.map_or(total_rows, |m| m.min(total_rows))
}

/// Single-pass conversion: the whole QVD (or its first `max_rows` rows) into
/// one Parquet file.
fn run(input: &str, output: &str, max_rows: Option<usize>) -> BoxResult<usize> {
    let t0 = Instant::now();
    let mut reader = open_qvd_stream(input)?;
    let n_cols = reader.header.fields.len();
    // The reader stops at `no_of_records`: lowering it keeps only the first
    // rows, read exactly as an uncapped run reads them.
    reader.header.no_of_records = row_limit(reader.header.no_of_records, max_rows);
    // Rows to convert, from the QVD header — lets the caller render a real
    // percentage instead of an indeterminate spinner. 0 if the header omitted it.
    let total_rows = reader.header.no_of_records;
    let (col_types, schema) = plan_columns(&reader);

    let file = File::create(output)?;
    let mut writer = ArrowWriter::try_new(file, schema.clone(), Some(writer_props(None)))?;

    // Emit a machine-parseable progress line to stderr at most ~5×/sec. The
    // Python caller (qvd_client) reads these and forwards them to the indexing
    // progress bar. Format is stable: `progress <done_rows> <total_rows>`.
    let mut last_progress = Instant::now();
    eprintln!("qvd2parquet: progress 0 {}", total_rows);

    let mut total: usize = 0;
    while let Some(chunk) = reader.next_chunk(CHUNK_ROWS)? {
        total += chunk.num_rows;
        if last_progress.elapsed().as_millis() >= 200 {
            eprintln!("qvd2parquet: progress {} {}", total, total_rows);
            last_progress = Instant::now();
        }
        writer.write(&chunk_to_batch(&chunk, &col_types, &schema)?)?;
    }
    writer.close()?;
    // Final 100% marker so the caller settles the bar at the true total.
    eprintln!("qvd2parquet: progress {} {}", total, total.max(total_rows));

    eprintln!(
        "qvd2parquet: {} rows, {} cols, {:.2}s",
        total,
        n_cols,
        t0.elapsed().as_secs_f64()
    );
    Ok(total)
}

// ---------------------------------------------------------------------------
// Resumable conversion
//
// Rows are written as a sequence of parts, each closed once its Parquet output
// reaches `part_bytes`. A part is written to a hidden temporary file, fsynced,
// then renamed into place, so a `part-NNNNN.parquet` that exists is complete.
// Its footer records which source it came from and which rows it holds
// (PART_KEY), so a later run can verify it without any other bookkeeping.
// A run first keeps the leading run of valid, contiguous parts, deletes the
// rest, converts from the first missing row, then splices every part into the
// output by copying their compressed column chunks (no decode, small memory).
// ---------------------------------------------------------------------------

const DEFAULT_PART_BYTES: u64 = 256 * 1024 * 1024;
/// Footer key describing a part. Bump PART_FORMAT when its meaning changes.
const PART_KEY: &str = "qvd2parquet.part";
const PART_FORMAT: u32 = 1;

/// Identity of the source file a part was converted from.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct SourceId {
    len: u64,
    mtime_ns: u128,
    total_rows: usize,
    /// Rows this conversion keeps (`--max-rows`, else `total_rows`). Parts
    /// written under one cap are never resumed under another.
    row_limit: usize,
}

impl SourceId {
    fn of(path: &str, total_rows: usize, row_limit: usize) -> std::io::Result<Self> {
        let meta = std::fs::metadata(path)?;
        let mtime_ns = meta
            .modified()?
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        Ok(SourceId { len: meta.len(), mtime_ns, total_rows, row_limit })
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct PartInfo {
    source: SourceId,
    start_row: usize,
    end_row: usize,
}

impl PartInfo {
    fn encode(&self) -> String {
        format!(
            "format={};source_len={};source_mtime_ns={};total_rows={};row_limit={};start_row={};end_row={}",
            PART_FORMAT,
            self.source.len,
            self.source.mtime_ns,
            self.source.total_rows,
            self.source.row_limit,
            self.start_row,
            self.end_row
        )
    }

    fn decode(s: &str) -> Option<Self> {
        let mut kv = std::collections::HashMap::new();
        for pair in s.split(';') {
            let (k, v) = pair.split_once('=')?;
            kv.insert(k, v);
        }
        if kv.get("format")?.parse::<u32>().ok()? != PART_FORMAT {
            return None;
        }
        let total_rows: usize = kv.get("total_rows")?.parse().ok()?;
        // Parts written before `--max-rows` existed carry no row_limit: they
        // come from an uncapped run, which keeps every row.
        let row_limit = match kv.get("row_limit") {
            Some(v) => v.parse().ok()?,
            None => total_rows,
        };
        Some(PartInfo {
            source: SourceId {
                len: kv.get("source_len")?.parse().ok()?,
                mtime_ns: kv.get("source_mtime_ns")?.parse().ok()?,
                total_rows,
                row_limit,
            },
            start_row: kv.get("start_row")?.parse().ok()?,
            end_row: kv.get("end_row")?.parse().ok()?,
        })
    }
}

fn part_path(dir: &Path, index: usize) -> PathBuf {
    dir.join(format!("part-{index:05}.parquet"))
}

fn part_index(path: &Path) -> Option<usize> {
    let name = path.file_name()?.to_str()?;
    name.strip_prefix("part-")?.strip_suffix(".parquet")?.parse().ok()
}

fn fsync_dir(dir: &Path) -> std::io::Result<()> {
    File::open(dir)?.sync_all()
}

/// A part's footer, if it is a readable part of this source with this schema
/// holding exactly the rows it claims.
fn read_part(path: &Path, source: SourceId, schema: &Schema) -> Option<PartInfo> {
    let file = File::open(path).ok()?;
    let meta = ParquetMetaDataReader::new().parse_and_finish(&file).ok()?;
    let fm = meta.file_metadata();
    let info = fm
        .key_value_metadata()?
        .iter()
        .find(|kv| kv.key == PART_KEY)
        .and_then(|kv| kv.value.as_deref())
        .and_then(PartInfo::decode)?;
    let arrow = parquet_to_arrow_schema(fm.schema_descr(), fm.key_value_metadata()).ok()?;
    let fields_match = arrow.fields().len() == schema.fields().len()
        && arrow.fields().iter().zip(schema.fields().iter()).all(|(a, b)| {
            a.name() == b.name() && a.data_type() == b.data_type()
        });
    let rows_match = usize::try_from(fm.num_rows()).ok()? == info.end_row - info.start_row;
    (info.source == source && fields_match && rows_match && info.end_row <= source.row_limit)
        .then_some(info)
}

/// Keep the parts that continue each other from row 0; delete everything else
/// (stale sources, gaps, unreadable or half-written files). Returns the row to
/// resume at and the index of the next part.
fn reconcile_parts(dir: &Path, source: SourceId, schema: &Schema) -> std::io::Result<(usize, usize)> {
    let mut entries: Vec<PathBuf> = std::fs::read_dir(dir)?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .collect();
    entries.sort();
    let mut next_row = 0usize;
    let mut next_index = 0usize;
    for path in entries {
        let kept = if part_index(&path) == Some(next_index) {
            read_part(&path, source, schema).filter(|info| info.start_row == next_row)
        } else {
            None
        };
        match kept {
            Some(info) => {
                next_row = info.end_row;
                next_index += 1;
            }
            // Anything else here (a later part after a gap, a half-written
            // temporary file, another source's part) cannot be trusted.
            None => {
                let _ = std::fs::remove_file(&path);
            }
        }
    }
    Ok((next_row, next_index))
}

/// Reads through to an inner reader, but moves every seek at or past
/// `index_start` forward by `shift` bytes. Wrapping the QVD file in this makes
/// `QvdStreamReader` (which reads the fixed-width row records at
/// `index_start + row * record_size`) start at row `shift / record_size`
/// instead of row 0, without patching the crate. Symbol tables, which sit
/// before `index_start`, are read unshifted.
struct ShiftedReader<R> {
    inner: R,
    index_start: Rc<Cell<u64>>,
    shift: Rc<Cell<u64>>,
}

impl<R: Read> Read for ShiftedReader<R> {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        self.inner.read(buf)
    }
}

impl<R: BufRead> BufRead for ShiftedReader<R> {
    fn fill_buf(&mut self) -> std::io::Result<&[u8]> {
        self.inner.fill_buf()
    }
    fn consume(&mut self, amt: usize) {
        self.inner.consume(amt)
    }
}

impl<R: Seek> Seek for ShiftedReader<R> {
    fn seek(&mut self, pos: SeekFrom) -> std::io::Result<u64> {
        match pos {
            SeekFrom::Start(p) if self.shift.get() > 0 && p >= self.index_start.get() => {
                let landed = self.inner.seek(SeekFrom::Start(p + self.shift.get()))?;
                Ok(landed - self.shift.get())
            }
            other => self.inner.seek(other),
        }
    }
}

/// Open `input` positioned at row `start_row`. The reader's row counter starts
/// at 0 again, and `header.no_of_records` is lowered to the rows remaining.
fn open_qvd_at(
    input: &str,
    start_row: usize,
) -> BoxResult<(QvdStreamReader<ShiftedReader<BufReader<File>>>, usize)> {
    let index_start = Rc::new(Cell::new(0));
    let shift = Rc::new(Cell::new(0));
    let mut file = BufReader::new(File::open(input)?);
    // The binary section starts right after the XML header's NUL terminator.
    let mut xml = Vec::new();
    file.read_until(0, &mut xml)?;
    let binary_start = xml.len() as u64;
    file.seek(SeekFrom::Start(0))?;
    let wrapped = ShiftedReader { inner: file, index_start: index_start.clone(), shift: shift.clone() };
    let mut reader = QvdStreamReader::open(wrapped)?;
    let total_rows = reader.header.no_of_records;
    if start_row > total_rows {
        return Err(format!("start row {start_row} is past the end ({total_rows} rows)").into());
    }
    if start_row > 0 {
        index_start.set(binary_start + reader.header.offset as u64);
        shift.set(start_row as u64 * reader.header.record_byte_size as u64);
        reader.header.no_of_records = total_rows - start_row;
    }
    Ok((reader, total_rows))
}

/// Write one finished part durably, then announce it on stderr.
fn finish_part(
    writer: ArrowWriter<File>,
    tmp: &Path,
    dir: &Path,
    index: usize,
    info: &PartInfo,
) -> BoxResult<()> {
    let file = writer.into_inner()?;
    file.sync_all()?;
    drop(file);
    let path = part_path(dir, index);
    std::fs::rename(tmp, &path)?;
    fsync_dir(dir)?;
    let bytes = std::fs::metadata(&path)?.len();
    // Stable, machine-parseable: `part <index> <start_row> <end_row> <bytes>`.
    eprintln!(
        "qvd2parquet: part {} {} {} {}",
        index, info.start_row, info.end_row, bytes
    );
    Ok(())
}

/// A writer for part `index`, writing to a hidden temporary file. Its range
/// goes into the footer when it is finished (`finish_part_with_range`).
fn new_part_writer(
    dir: &Path,
    index: usize,
    schema: &Arc<Schema>,
) -> BoxResult<(ArrowWriter<File>, PathBuf)> {
    let tmp = dir.join(format!(".part-{index:05}.parquet.tmp"));
    let file = File::create(&tmp)?;
    Ok((ArrowWriter::try_new(file, schema.clone(), Some(writer_props(None)))?, tmp))
}

/// Convert the rows not yet covered by parts in `dir`, then splice all parts
/// into `output`. Keeps only the first `max_rows` rows when given. Safe to
/// re-run after any interruption.
fn run_resumable(
    input: &str,
    output: &str,
    dir: &Path,
    part_bytes: u64,
    max_rows: Option<usize>,
) -> BoxResult<usize> {
    let t0 = Instant::now();
    std::fs::create_dir_all(dir)?;

    // Plan from a reader at row 0 (schema needs the full symbol tables only).
    let (probe, file_rows) = open_qvd_at(input, 0)?;
    let (col_types, schema) = plan_columns(&probe);
    drop(probe);
    // From here on `total_rows` is the rows this run keeps, which is what the
    // progress, resume and part lines report.
    let total_rows = row_limit(file_rows, max_rows);
    let source = SourceId::of(input, file_rows, total_rows)?;

    let (start_row, first_index) = reconcile_parts(dir, source, &schema)?;
    eprintln!("qvd2parquet: resume {} {} {}", start_row, first_index, total_rows);
    eprintln!("qvd2parquet: progress {} {}", start_row, total_rows);

    let mut index = first_index;
    if start_row < total_rows || (total_rows == 0 && first_index == 0) {
        let (mut reader, _) = open_qvd_at(input, start_row)?;
        // The reader counts from `start_row` and stops at `no_of_records`.
        reader.header.no_of_records = total_rows - start_row;
        let mut part_start = start_row;
        let mut row = start_row;
        let mut current: Option<(ArrowWriter<File>, PathBuf)> = None;
        let mut last_progress = Instant::now();
        while let Some(chunk) = reader.next_chunk(CHUNK_ROWS)? {
            if current.is_none() {
                current = Some(new_part_writer(dir, index, &schema)?);
            }
            let (writer, _) = current.as_mut().unwrap();
            writer.write(&chunk_to_batch(&chunk, &col_types, &schema)?)?;
            row += chunk.num_rows;
            if last_progress.elapsed().as_millis() >= 200 {
                eprintln!("qvd2parquet: progress {} {}", row, total_rows);
                last_progress = Instant::now();
            }
            let size = writer.bytes_written() as u64 + writer.in_progress_size() as u64;
            if size >= part_bytes && row < total_rows {
                let (writer, tmp) = current.take().unwrap();
                // The footer is written at close, so the real range goes in now.
                finish_part_with_range(writer, &tmp, dir, index, source, part_start, row)?;
                index += 1;
                part_start = row;
            }
        }
        match current.take() {
            Some((writer, tmp)) => {
                finish_part_with_range(writer, &tmp, dir, index, source, part_start, row)?;
                index += 1;
            }
            None if index == 0 => {
                // An empty QVD still needs one (empty) part to carry the schema.
                let (writer, tmp) = new_part_writer(dir, 0, &schema)?;
                finish_part_with_range(writer, &tmp, dir, 0, source, 0, 0)?;
                index = 1;
            }
            None => {}
        }
        if row != total_rows {
            return Err(format!("read {row} rows, header says {total_rows}").into());
        }
    }
    eprintln!("qvd2parquet: progress {} {}", total_rows, total_rows);

    let parts: Vec<PathBuf> = (0..index).map(|i| part_path(dir, i)).collect();
    let merged = merge_parts(&parts, Path::new(output))?;
    if merged != total_rows {
        return Err(format!("merged {merged} rows, expected {total_rows}").into());
    }
    eprintln!(
        "qvd2parquet: {} rows, {} cols, {} parts, {:.2}s",
        total_rows,
        schema.fields().len(),
        parts.len(),
        t0.elapsed().as_secs_f64()
    );
    Ok(total_rows)
}

/// The footer is written when the writer closes, and only then is the part's
/// end row known: record it in the writer's metadata just before closing.
fn finish_part_with_range(
    mut writer: ArrowWriter<File>,
    tmp: &Path,
    dir: &Path,
    index: usize,
    source: SourceId,
    start_row: usize,
    end_row: usize,
) -> BoxResult<()> {
    let info = PartInfo { source, start_row, end_row };
    writer.append_key_value_metadata(KeyValue::new(PART_KEY.to_string(), info.encode()));
    finish_part(writer, tmp, dir, index, &info)
}

/// Splice `parts` into one Parquet file at `output` by copying each part's
/// compressed column chunks as they are (streamed through a small buffer; no
/// decoding). Keeps the Arrow schema, drops the per-part bookkeeping key.
fn merge_parts(parts: &[PathBuf], output: &Path) -> BoxResult<usize> {
    if parts.is_empty() {
        return Err("no parts to merge".into());
    }
    let inputs = parts
        .iter()
        .map(|p| {
            let file = File::open(p)?;
            let meta = ParquetMetaDataReader::new()
                .with_page_index_policy(PageIndexPolicy::Optional)
                .parse_and_finish(&file)?;
            Ok((file, meta))
        })
        .collect::<BoxResult<Vec<_>>>()?;

    let first = inputs[0].1.file_metadata();
    for (_, meta) in inputs.iter().skip(1) {
        if meta.file_metadata().schema() != first.schema() {
            return Err("parts do not share one schema".into());
        }
    }
    let key_value: Vec<KeyValue> = first
        .key_value_metadata()
        .map(|kvs| kvs.iter().filter(|kv| kv.key != PART_KEY).cloned().collect())
        .unwrap_or_default();
    let props = Arc::new(writer_props(Some(key_value)));
    let out = File::create(output)?;
    let mut writer =
        SerializedFileWriter::new(out, first.schema_descr().root_schema_ptr(), props)?;

    let mut rows = 0usize;
    for (input, meta) in &inputs {
        let column_indexes = meta.column_index();
        let offset_indexes = meta.offset_index();
        for (rg_idx, rg) in meta.row_groups().iter().enumerate() {
            let rg_column_indexes = column_indexes.and_then(|ci| ci.get(rg_idx));
            let rg_offset_indexes = offset_indexes.and_then(|oi| oi.get(rg_idx));
            let mut rg_out = writer.next_row_group()?;
            for (col_idx, column) in rg.columns().iter().enumerate() {
                let result = ColumnCloseResult {
                    bytes_written: column.compressed_size() as _,
                    rows_written: rg.num_rows() as _,
                    metadata: column.clone(),
                    bloom_filter: None,
                    column_index: rg_column_indexes.and_then(|row| row.get(col_idx)).cloned(),
                    offset_index: rg_offset_indexes.and_then(|row| row.get(col_idx)).cloned(),
                };
                rg_out.append_column(input, result)?;
            }
            rg_out.close()?;
            rows += rg.num_rows() as usize;
        }
    }
    let out = writer.into_inner()?;
    out.sync_all()?;
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    use arrow::array::{Array, Int64Array, StringArray};
    use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;

    /// A QVD with `rows` rows (an int id, a text column with repeats, and
    /// some nulls), written by the qvd crate's own writer.
    fn make_qvd(dir: &Path, rows: usize) -> String {
        let ids = (0..rows).map(|i| Some(i.to_string())).collect();
        let names = (0..rows)
            .map(|i| if i % 97 == 0 { None } else { Some(format!("name-{}", i % 1000)) })
            .collect();
        let table = qvd::QvdTableBuilder::new("t")
            .add_column("id", ids)
            .add_column("name", names)
            .build();
        let path = dir.join("t.qvd");
        qvd::write_qvd_file(&table, path.to_str().unwrap()).unwrap();
        path.to_str().unwrap().to_string()
    }

    fn tempdir(tag: &str) -> PathBuf {
        let dir = env::temp_dir().join(format!(
            "qvd2parquet-test-{tag}-{}-{}",
            std::process::id(),
            Instant::now().elapsed().as_nanos()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    /// Every row as (id, name), in file order.
    fn read_rows(path: &Path) -> Vec<(Option<i64>, Option<String>)> {
        let reader = ParquetRecordBatchReaderBuilder::try_new(File::open(path).unwrap())
            .unwrap()
            .build()
            .unwrap();
        let mut out = Vec::new();
        for batch in reader {
            let batch = batch.unwrap();
            let ids = batch.column(0).as_any().downcast_ref::<Int64Array>().unwrap();
            let names = batch.column(1).as_any().downcast_ref::<StringArray>().unwrap();
            for i in 0..batch.num_rows() {
                out.push((
                    (!ids.is_null(i)).then(|| ids.value(i)),
                    (!names.is_null(i)).then(|| names.value(i).to_string()),
                ));
            }
        }
        out
    }

    fn parts_in(dir: &Path) -> Vec<String> {
        let mut names: Vec<String> = std::fs::read_dir(dir)
            .unwrap()
            .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
            .collect();
        names.sort();
        names
    }

    const ROWS: usize = 4 * CHUNK_ROWS + 123;

    #[test]
    fn parts_merge_to_the_same_rows_as_a_single_pass() {
        let dir = tempdir("same");
        let qvd = make_qvd(&dir, ROWS);
        let single = dir.join("single.parquet");
        run(&qvd, single.to_str().unwrap(), None).unwrap();

        // part_bytes = 1 closes a part after every chunk.
        let merged = dir.join("merged.parquet");
        let parts = dir.join("parts");
        let rows = run_resumable(&qvd, merged.to_str().unwrap(), &parts, 1, None).unwrap();

        assert_eq!(rows, ROWS);
        assert_eq!(parts_in(&parts).len(), 5, "one part per 65,536-row chunk");
        assert_eq!(read_rows(&merged), read_rows(&single));
        // The merged file carries no part bookkeeping, only the data.
        let file = File::open(&merged).unwrap();
        let meta = ParquetMetaDataReader::new().parse_and_finish(&file).unwrap();
        let kvs = meta.file_metadata().key_value_metadata().cloned().unwrap_or_default();
        assert!(kvs.iter().all(|kv| kv.key != PART_KEY));
    }

    #[test]
    fn a_large_part_size_gives_one_part() {
        let dir = tempdir("one");
        let qvd = make_qvd(&dir, ROWS);
        let parts = dir.join("parts");
        run_resumable(&qvd, dir.join("o.parquet").to_str().unwrap(), &parts, DEFAULT_PART_BYTES, None)
            .unwrap();
        assert_eq!(parts_in(&parts), vec!["part-00000.parquet"]);
    }

    #[test]
    fn resume_keeps_valid_parts_and_redoes_only_the_rest() {
        let dir = tempdir("resume");
        let qvd = make_qvd(&dir, ROWS);
        let single = dir.join("single.parquet");
        run(&qvd, single.to_str().unwrap(), None).unwrap();
        let parts = dir.join("parts");
        let out = dir.join("out.parquet");
        run_resumable(&qvd, out.to_str().unwrap(), &parts, 1, None).unwrap();

        // An interrupted run: parts 0-1 complete, part 2 torn, a temporary
        // file left behind, parts 3-4 never written.
        std::fs::remove_file(part_path(&parts, 3)).unwrap();
        std::fs::remove_file(part_path(&parts, 4)).unwrap();
        std::fs::write(part_path(&parts, 2), b"PAR1 torn").unwrap();
        std::fs::write(parts.join(".part-00003.parquet.tmp"), b"half").unwrap();
        std::fs::remove_file(&out).unwrap();
        let kept: Vec<_> = (0..2).map(|i| std::fs::read(part_path(&parts, i)).unwrap()).collect();

        let schema = plan_columns(&open_qvd_at(&qvd, 0).unwrap().0).1;
        let source = SourceId::of(&qvd, ROWS, ROWS).unwrap();
        assert_eq!(reconcile_parts(&parts, source, &schema).unwrap(), (2 * CHUNK_ROWS, 2));

        run_resumable(&qvd, out.to_str().unwrap(), &parts, 1, None).unwrap();
        assert_eq!(read_rows(&out), read_rows(&single));
        for (i, bytes) in kept.iter().enumerate() {
            assert_eq!(&std::fs::read(part_path(&parts, i)).unwrap(), bytes, "part {i} was rewritten");
        }
        assert!(!parts.join(".part-00003.parquet.tmp").exists());
    }

    #[test]
    fn a_part_after_a_gap_is_not_trusted() {
        let dir = tempdir("gap");
        let qvd = make_qvd(&dir, ROWS);
        let parts = dir.join("parts");
        run_resumable(&qvd, dir.join("o.parquet").to_str().unwrap(), &parts, 1, None).unwrap();
        std::fs::remove_file(part_path(&parts, 1)).unwrap();

        let schema = plan_columns(&open_qvd_at(&qvd, 0).unwrap().0).1;
        let source = SourceId::of(&qvd, ROWS, ROWS).unwrap();
        assert_eq!(reconcile_parts(&parts, source, &schema).unwrap(), (CHUNK_ROWS, 1));
        assert_eq!(parts_in(&parts), vec!["part-00000.parquet"]);
    }

    #[test]
    fn parts_of_a_changed_source_are_discarded() {
        let dir = tempdir("stale");
        let qvd = make_qvd(&dir, ROWS);
        let parts = dir.join("parts");
        run_resumable(&qvd, dir.join("o.parquet").to_str().unwrap(), &parts, 1, None).unwrap();

        let schema = plan_columns(&open_qvd_at(&qvd, 0).unwrap().0).1;
        let mut changed = SourceId::of(&qvd, ROWS, ROWS).unwrap();
        changed.mtime_ns += 1;
        assert_eq!(reconcile_parts(&parts, changed, &schema).unwrap(), (0, 0));
        assert!(parts_in(&parts).is_empty());
    }

    #[test]
    fn reading_from_a_start_row_matches_the_tail_of_a_full_read() {
        let dir = tempdir("seek");
        let qvd = make_qvd(&dir, ROWS);
        let start = CHUNK_ROWS + 7; // not on a chunk boundary
        let (mut full, total) = open_qvd_at(&qvd, 0).unwrap();
        let (mut tail, _) = open_qvd_at(&qvd, start).unwrap();
        assert_eq!(total, ROWS);

        let ids = |r: &mut QvdStreamReader<_>| {
            let mut v = Vec::new();
            while let Some(c) = r.next_chunk(1000).unwrap() {
                for val in &c.columns[0] {
                    v.push(format!("{val:?}"));
                }
            }
            v
        };
        let all = ids(&mut full);
        assert_eq!(ids(&mut tail), all[start..].to_vec());
    }

    #[test]
    fn an_empty_qvd_still_produces_a_readable_file() {
        let dir = tempdir("empty");
        let qvd = make_qvd(&dir, 0);
        let out = dir.join("o.parquet");
        let rows = run_resumable(&qvd, out.to_str().unwrap(), &dir.join("parts"), 1, None).unwrap();
        assert_eq!(rows, 0);
        assert!(read_rows(&out).is_empty());
    }

    #[test]
    fn part_info_round_trips_and_rejects_other_formats() {
        let info = PartInfo {
            source: SourceId { len: 10, mtime_ns: 1_700_000_000_123_456_789, total_rows: 99, row_limit: 42 },
            start_row: 5,
            end_row: 9,
        };
        assert_eq!(PartInfo::decode(&info.encode()), Some(info));
        assert_eq!(PartInfo::decode(&info.encode().replace("format=1", "format=2")), None);
        assert_eq!(PartInfo::decode("garbage"), None);
    }

    /// Caps around chunk boundaries, below and above the row count.
    const CAPS: [usize; 7] = [1, CHUNK_ROWS - 1, CHUNK_ROWS, CHUNK_ROWS + 7, 3 * CHUNK_ROWS + 5, ROWS, ROWS + 1000];

    #[test]
    fn a_cap_keeps_exactly_the_first_rows_in_one_pass() {
        let dir = tempdir("cap-run");
        let qvd = make_qvd(&dir, ROWS);
        let full = dir.join("full.parquet");
        run(&qvd, full.to_str().unwrap(), None).unwrap();
        let all = read_rows(&full);
        for cap in CAPS {
            let out = dir.join(format!("cap-{cap}.parquet"));
            let rows = run(&qvd, out.to_str().unwrap(), Some(cap)).unwrap();
            let want = cap.min(ROWS);
            assert_eq!(rows, want, "cap {cap}");
            assert_eq!(read_rows(&out), all[..want].to_vec(), "cap {cap}");
        }
    }

    #[test]
    fn a_cap_keeps_exactly_the_first_rows_across_parts() {
        let dir = tempdir("cap-parts");
        let qvd = make_qvd(&dir, ROWS);
        let full = dir.join("full.parquet");
        run(&qvd, full.to_str().unwrap(), None).unwrap();
        let all = read_rows(&full);
        for cap in CAPS {
            let out = dir.join(format!("cap-{cap}.parquet"));
            let parts = dir.join(format!("parts-{cap}"));
            // part_bytes = 1 closes a part after every chunk.
            let rows = run_resumable(&qvd, out.to_str().unwrap(), &parts, 1, Some(cap)).unwrap();
            let want = cap.min(ROWS);
            assert_eq!(rows, want, "cap {cap}");
            assert_eq!(read_rows(&out), all[..want].to_vec(), "cap {cap}");
            assert_eq!(parts_in(&parts).len(), want.div_ceil(CHUNK_ROWS), "cap {cap}");
        }
    }

    #[test]
    fn an_interrupted_capped_run_resumes_to_the_same_rows() {
        let dir = tempdir("cap-resume");
        let qvd = make_qvd(&dir, ROWS);
        let cap = 3 * CHUNK_ROWS + 5;
        let single = dir.join("single.parquet");
        run(&qvd, single.to_str().unwrap(), Some(cap)).unwrap();
        let parts = dir.join("parts");
        let out = dir.join("out.parquet");
        run_resumable(&qvd, out.to_str().unwrap(), &parts, 1, Some(cap)).unwrap();
        // Lose the last two parts and the output, as a crash would.
        std::fs::remove_file(part_path(&parts, 3)).unwrap();
        std::fs::remove_file(part_path(&parts, 2)).unwrap();
        std::fs::remove_file(&out).unwrap();

        let schema = plan_columns(&open_qvd_at(&qvd, 0).unwrap().0).1;
        let source = SourceId::of(&qvd, ROWS, cap).unwrap();
        assert_eq!(reconcile_parts(&parts, source, &schema).unwrap(), (2 * CHUNK_ROWS, 2));

        assert_eq!(run_resumable(&qvd, out.to_str().unwrap(), &parts, 1, Some(cap)).unwrap(), cap);
        assert_eq!(read_rows(&out), read_rows(&single));
    }

    #[test]
    fn parts_written_under_another_cap_are_not_resumed() {
        let dir = tempdir("cap-other");
        let qvd = make_qvd(&dir, ROWS);
        let schema = plan_columns(&open_qvd_at(&qvd, 0).unwrap().0).1;
        let parts = dir.join("parts");
        let out = dir.join("o.parquet");
        // Uncapped parts, then capped ones (and back): each change of cap
        // starts over instead of splicing rows from the other run.
        for (written, read) in [(None, Some(CHUNK_ROWS + 7)), (Some(CHUNK_ROWS + 7), None), (Some(10), Some(20))] {
            let _ = std::fs::remove_dir_all(&parts);
            run_resumable(&qvd, out.to_str().unwrap(), &parts, 1, written).unwrap();
            let source = SourceId::of(&qvd, ROWS, row_limit(ROWS, read)).unwrap();
            assert_eq!(reconcile_parts(&parts, source, &schema).unwrap(), (0, 0), "{written:?} -> {read:?}");
            assert!(parts_in(&parts).is_empty());
        }
    }

    #[test]
    fn a_cap_at_or_above_the_row_count_resumes_uncapped_parts() {
        // Such a cap keeps every row, so the parts are the same rows either way.
        let dir = tempdir("cap-noop");
        let qvd = make_qvd(&dir, ROWS);
        let schema = plan_columns(&open_qvd_at(&qvd, 0).unwrap().0).1;
        let parts = dir.join("parts");
        run_resumable(&qvd, dir.join("o.parquet").to_str().unwrap(), &parts, 1, None).unwrap();
        let source = SourceId::of(&qvd, ROWS, row_limit(ROWS, Some(ROWS + 1))).unwrap();
        assert_eq!(reconcile_parts(&parts, source, &schema).unwrap(), (ROWS, 5));
    }

    #[test]
    fn parts_from_before_caps_existed_read_as_uncapped() {
        let legacy = "format=1;source_len=10;source_mtime_ns=7;total_rows=99;start_row=0;end_row=9";
        let info = PartInfo::decode(legacy).unwrap();
        assert_eq!(info.source.row_limit, 99);
        assert_eq!(info.source.total_rows, 99);
    }

    fn ct(c: ColType) -> &'static str {
        match c {
            ColType::Date => "date",
            ColType::Timestamp => "timestamp",
            ColType::Time => "time",
            ColType::Int => "int",
            ColType::Double => "double",
            ColType::Text => "text",
        }
    }

    #[test]
    fn date_epoch_anchors() {
        // Serial 25569 is the Unix epoch (1970-01-01) → Date32 day 0.
        assert_eq!(serial_to_date32(25_569.0), 0);
        assert_eq!(serial_to_date32(25_570.0), 1);
        assert_eq!(serial_to_date32(25_568.0), -1);
        // 2019-01-01 is 17897 days after the Unix epoch; Qlik serial 43466.
        assert_eq!(serial_to_date32(43_466.0), 17_897);
    }

    #[test]
    fn timestamp_epoch_and_fraction() {
        assert_eq!(serial_to_micros(25_569.0), 0);
        // Half a day past the epoch == 12:00:00 == 43_200s.
        assert_eq!(serial_to_micros(25_569.5), 43_200 * 1_000_000);
    }

    #[test]
    fn time_of_day_keeps_only_fraction() {
        assert_eq!(serial_to_time_micros(0.0), 0);
        assert_eq!(serial_to_time_micros(0.5), 43_200 * 1_000_000); // 12:00:00
        // A timestamp-shaped serial (date + .75) yields only the 18:00 part.
        assert_eq!(serial_to_time_micros(43_831.75), 64_800 * 1_000_000);
        // Stays strictly inside [0, one day).
        assert!(serial_to_time_micros(0.999_999_999) < MICROS_PER_DAY);
    }

    #[test]
    fn classify_uses_tags_for_temporal() {
        let numeric = [QvdSymbol::Int(1), QvdSymbol::Int(2)];
        assert_eq!(
            ct(classify(&["$numeric".into(), "$timestamp".into()], "UNKNOWN", &numeric)),
            "timestamp"
        );
        assert_eq!(ct(classify(&["$date".into()], "UNKNOWN", &numeric)), "date");
        assert_eq!(ct(classify(&["$time".into()], "UNKNOWN", &numeric)), "time");
    }

    #[test]
    fn classify_falls_back_to_number_format() {
        let numeric = [QvdSymbol::Double(1.0)];
        // No semantic tags, but NumberFormat.Type names the type.
        assert_eq!(ct(classify(&[], "DATE", &numeric)), "date");
        assert_eq!(ct(classify(&[], "TIMESTAMP", &numeric)), "timestamp");
        // REAL/INTEGER are not temporal → plain numeric inference.
        assert_eq!(ct(classify(&[], "REAL", &numeric)), "double");
    }

    #[test]
    fn classify_guards_against_text_columns() {
        // A column tagged as a date but actually holding text must not be
        // coerced to a temporal type (which would null out every value).
        let textual = [QvdSymbol::Int(1), QvdSymbol::Text("not a date".into())];
        assert_eq!(ct(classify(&["$date".into()], "DATE", &textual)), "text");
        // An empty symbol table defaults to text rather than a bogus date.
        assert_eq!(ct(classify(&["$timestamp".into()], "TIMESTAMP", &[])), "text");
    }
}
