use std::fs::File;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::sync::Arc;

use arrow::array::{
    ArrayRef, Date32Array, Float64Array, Int64Array, LargeStringBuilder, Time64MicrosecondArray,
    TimestampMicrosecondArray,
};
use arrow::compute::{cast, take};
use arrow::datatypes::{DataType, Field, Schema};
use arrow::record_batch::RecordBatch;
use qvd::{
    header::parse_xml_header, index::read_field_index, symbol::read_symbols, QvdSymbol,
    QvdTableHeader,
};

use super::{
    classify, serial_to_date32, serial_to_micros, serial_to_time_micros, BoxResult, ColType,
    CHUNK_ROWS,
};

/// Convert each distinct value once. A dictionary can exceed 2 GiB even when
/// each output batch fits comfortably in the existing Utf8 schema.
fn dictionary(kind: ColType, symbols: &[QvdSymbol]) -> ArrayRef {
    let numbers = symbols.iter().map(QvdSymbol::as_f64);
    let finite = numbers.clone().map(|v| v.filter(|x| x.is_finite()));
    match kind {
        ColType::Date => Arc::new(Date32Array::from_iter(
            finite.map(|v| v.map(serial_to_date32)),
        )),
        ColType::Timestamp => Arc::new(TimestampMicrosecondArray::from_iter(
            finite.map(|v| v.map(serial_to_micros)),
        )),
        ColType::Time => Arc::new(Time64MicrosecondArray::from_iter(
            finite.map(|v| v.map(serial_to_time_micros)),
        )),
        ColType::Double => Arc::new(Float64Array::from_iter(numbers)),
        ColType::Int => Arc::new(Int64Array::from_iter(symbols.iter().map(|v| match v {
            QvdSymbol::Int(i) | QvdSymbol::DualInt(i, _) => Some(i64::from(*i)),
            _ => None,
        }))),
        ColType::Text => {
            let mut strings = LargeStringBuilder::new();
            for value in symbols {
                match value {
                    QvdSymbol::Text(s) | QvdSymbol::DualInt(_, s) | QvdSymbol::DualDouble(_, s) => {
                        strings.append_value(s)
                    }
                    _ => strings.append_value(value.to_string_repr()),
                }
            }
            Arc::new(strings.finish())
        }
    }
}

pub(super) struct Reader {
    file: BufReader<File>,
    header: QvdTableHeader,
    index_start: u64,
    dictionaries: Vec<ArrayRef>,
    pub schema: Arc<Schema>,
    pub rows: usize,
    remaining: usize,
}

impl Reader {
    pub fn open(path: &str) -> BoxResult<Self> {
        let mut file = BufReader::new(File::open(path)?);
        let mut xml = Vec::new();
        file.read_until(0, &mut xml)?;
        let binary = xml.len() as u64;
        if xml.pop() != Some(0) {
            return Err("missing QVD header terminator".into());
        }
        let header = parse_xml_header(std::str::from_utf8(&xml)?)?;
        let index_start = binary
            .checked_add(header.offset as u64)
            .ok_or("invalid QVD index offset")?;
        if index_start > file.get_ref().metadata()?.len() {
            return Err("truncated QVD dictionaries".into());
        }
        let mut dictionaries = Vec::new();
        let mut fields = Vec::new();
        for field in &header.fields {
            // The crate expects offsets relative to its input buffer. Give it
            // just this field so raw bytes and owned strings die each iteration.
            if field
                .offset
                .checked_add(field.length)
                .is_none_or(|end| end > header.offset)
                || field.no_of_symbols > field.length
                || field.bit_width > 63
                || field.bit_offset.checked_add(field.bit_width).is_none()
            {
                return Err(format!("invalid QVD field {}", field.field_name).into());
            }
            file.seek(SeekFrom::Start(binary + field.offset as u64))?;
            let mut raw = vec![0; field.length];
            file.read_exact(&mut raw)?;
            let mut local = field.clone();
            local.offset = 0;
            let symbols = read_symbols(&raw, &local)?;
            drop(raw);
            let kind = classify(&field.tags, &field.number_format.format_type, &symbols);
            let values = dictionary(kind, &symbols);
            let dtype = match values.data_type() {
                DataType::LargeUtf8 => DataType::Utf8,
                other => other.clone(),
            };
            fields.push(Field::new(&field.field_name, dtype, true));
            dictionaries.push(values);
        }
        let rows = header.no_of_records;
        Ok(Self {
            file,
            header,
            index_start,
            dictionaries,
            schema: Arc::new(Schema::new(fields)),
            rows,
            remaining: 0,
        })
    }

    pub fn select(&mut self, start: usize, end: usize) -> BoxResult<()> {
        if start > end || end > self.rows {
            return Err("invalid QVD row range".into());
        }
        let offset = start
            .checked_mul(self.header.record_byte_size)
            .and_then(|n| self.index_start.checked_add(n as u64))
            .ok_or("invalid QVD row offset")?;
        self.file.seek(SeekFrom::Start(offset))?;
        self.remaining = end - start;
        Ok(())
    }

    pub fn next_batch(&mut self) -> BoxResult<Option<RecordBatch>> {
        if self.remaining == 0 {
            return Ok(None);
        }
        let rows = self.remaining.min(CHUNK_ROWS);
        let width = self.header.record_byte_size;
        let mut records = vec![0; rows.checked_mul(width).ok_or("invalid QVD batch size")?];
        self.file.read_exact(&mut records)?;
        let mut arrays = Vec::new();
        for (field, values) in self.header.fields.iter().zip(&self.dictionaries) {
            // A constant field can have zero width. Negative and unknown
            // symbol indices represent null, as in QvdStreamReader.
            let indices = Int64Array::from_iter((0..rows).map(|i| {
                let id = read_field_index(&records[i * width..(i + 1) * width], field);
                (id >= 0 && (id as usize) < values.len()).then_some(id)
            }));
            let array = take(values.as_ref(), &indices, None)?;
            arrays.push(if array.data_type() == &DataType::LargeUtf8 {
                cast(&array, &DataType::Utf8)?
            } else {
                array
            });
        }
        self.remaining -= rows;
        Ok(Some(RecordBatch::try_new(self.schema.clone(), arrays)?))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow::array::{Array, StringArray};

    #[test]
    fn mixed_values_and_empty_dictionaries_preserve_nulls_and_labels() {
        let mut table = qvd::QvdTableBuilder::new("mixed")
            .add_column(
                "label",
                vec![Some("a".into()), Some("b".into()), Some("c".into()), None],
            )
            .add_column("empty", vec![None; 4])
            .build();
        table.symbols[0] = vec![
            QvdSymbol::Int(42),
            QvdSymbol::DualDouble(2.5, "two and a half".into()),
            QvdSymbol::Text("λ".into()),
        ];
        table.row_indices[0] = vec![0, 1, 2, -1];
        let path = std::env::temp_dir().join(format!("qvd-mixed-{}.qvd", std::process::id()));
        qvd::write_qvd_file(&table, path.to_str().unwrap()).unwrap();
        let mut reader = Reader::open(path.to_str().unwrap()).unwrap();
        std::fs::remove_file(path).unwrap();
        reader.select(0, 4).unwrap();
        let batch = reader.next_batch().unwrap().unwrap();
        let labels = batch
            .column(0)
            .as_any()
            .downcast_ref::<StringArray>()
            .unwrap();
        assert_eq!(
            labels.iter().collect::<Vec<_>>(),
            [Some("42"), Some("two and a half"), Some("λ"), None]
        );
        assert_eq!(batch.column(1).null_count(), 4);
    }
}
