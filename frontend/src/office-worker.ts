/* The parser of a Word or Excel preview, in a module Web Worker. The page starts one
 * worker for each file, sends it the bytes, and ends it when it answers or when its time is over.
 * The worker has no DOM and no page state. It runs no macro, script or formula from the file:
 * mammoth converts a document to plain HTML and reads no linked file, and SheetJS reads the
 * values that the workbook stored, with no calculation. The page then rebuilds the document
 * through its own allowlist and shows sheet cells as text. These are application guards; the
 * browser's worker and the page's rebuild are what keep file content out of the page. */
import * as mammoth from 'mammoth';
import {read, type CellObject, type ParsingOptions, type WorkSheet} from 'xlsx';
import {checkPackage, CELL_TEXT_LIMIT, FILE_LIMIT, COLUMN_LIMIT, DOCUMENT_TEXT_LIMIT, ROW_LIMIT, SHEET_LIMIT,
  type Answer, type OfficeKind, type Parsed, type Sheet, type Verdict} from './office-limits';

const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/bmp']);
// Title and subtitle paragraphs read as headings; underline and strike keep their marks.
const STYLE_MAP = ["p[style-name='Title'] => h1:fresh", "p[style-name='Subtitle'] => h2:fresh", 'u => u', 'strike => s'];

class TooLarge extends Error {}

async function docx(data: ArrayBuffer): Promise<Parsed> {
  const result = await mammoth.convertToHtml({arrayBuffer: data}, {
    styleMap: STYLE_MAP, includeDefaultStyleMap: true, ignoreEmptyParagraphs: false,
    // Never read a file that the document links to; mammoth's own default, stated here.
    externalFileAccess: false,
    // An embedded image becomes a data URL of a raster type; any other image is left out.
    convertImage: mammoth.images.imgElement(async image => {
      const type = (image.contentType || '').toLowerCase();
      if (!IMAGE_TYPES.has(type)) return {src: ''};
      return {src: `data:${type};base64,${await image.readAsBase64String()}`};
    }),
  });
  if (result.value.length > DOCUMENT_TEXT_LIMIT) throw new TooLarge();
  return {kind: 'docx', html: result.value};
}

function text(cell: CellObject | undefined): string {
  if (!cell) return '';
  const value = cell.w ?? (cell.v === undefined || cell.v === null ? '' : String(cell.v));
  return value.length > CELL_TEXT_LIMIT ? value.slice(0, CELL_TEXT_LIMIT - 1) + '…' : value;
}

function range(ref: string | undefined) {
  const match = /^\$?([A-Z]+)\$?(\d+)(?::\$?([A-Z]+)\$?(\d+))?$/.exec(ref || '');
  if (!match) return {rows: 0, columns: 0};
  const column = (name: string) => [...name].reduce((n, c) => n * 26 + c.charCodeAt(0) - 64, 0);
  return {rows: Number(match[4] ?? match[2]), columns: column(match[3] ?? match[1])};
}

type DenseWorkSheet = WorkSheet & {'!data'?: (CellObject[] | undefined)[]; '!fullref'?: string};

function sheet(name: string, hidden: boolean, ws: WorkSheet | undefined): Sheet {
  const dense = ws as DenseWorkSheet | undefined;
  const data = dense?.['!data'] ?? [];
  const rows: string[][] = [];
  let width = 0, wide = 0;
  for (let r = 0; r < Math.min(data.length, ROW_LIMIT); r++) {
    const source = data[r] ?? [], row: string[] = [];
    for (let c = 0; c < Math.min(source.length, COLUMN_LIMIT); c++) row.push(text(source[c]));
    while (row.length && !row[row.length - 1]) row.pop();
    for (let c = source.length - 1; c >= COLUMN_LIMIT && c >= wide; c--) if (source[c]) {wide = c + 1; break;}
    width = Math.max(width, row.length);
    rows.push(row);
  }
  while (rows.length && !rows[rows.length - 1].length) rows.pop();
  const merges = (ws?.['!merges'] ?? [])
    .filter(m => m.s.r < ROW_LIMIT && m.s.c < COLUMN_LIMIT && m.e.r >= m.s.r && m.e.c >= m.s.c && (m.e.r > m.s.r || m.e.c > m.s.c))
    .slice(0, 10000)
    .map(m => [m.s.r, m.s.c, Math.min(m.e.r, ROW_LIMIT - 1), Math.min(m.e.c, COLUMN_LIMIT - 1)] as [number, number, number, number]);
  // SheetJS keeps the sheet's whole range in !fullref only when it stopped at the row limit.
  const fullref = dense?.['!fullref'];
  return {name, hidden, rows, merges,
    totalRows: fullref ? Math.max(range(fullref).rows, rows.length) : rows.length, totalColumns: Math.max(width, wide)};
}

function xlsx(data: ArrayBuffer): Parsed {
  const indices = Array.from({length: SHEET_LIMIT}, (_, i) => i);
  // No formulas, styles, HTML or macros are kept, and nothing is recalculated: each cell keeps
  // the value the file stored, shown with its number format.
  const options: ParsingOptions & {sheets?: number[]} = {type: 'array', dense: true, cellFormula: false, cellHTML: false, cellStyles: false,
    cellNF: false, cellDates: false, sheetRows: ROW_LIMIT, sheets: indices, bookVBA: false, bookFiles: false, WTF: false};
  const book = read(new Uint8Array(data), options);
  const meta = book.Workbook?.Sheets ?? [];
  const sheets = book.SheetNames.slice(0, SHEET_LIMIT).map((name, i) => sheet(name, !!meta[i]?.Hidden, book.Sheets[name]));
  return {kind: 'xlsx', sheets, totalSheets: book.SheetNames.length};
}

const OLE = [0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1];
const oleVerdict = (bytes: Uint8Array): Verdict => bytes.length > FILE_LIMIT ? 'large'
  : OLE.every((value, i) => bytes[i] === value) ? 'ok' : 'malformed';

self.onmessage = async (event: MessageEvent<{kind: OfficeKind; data: ArrayBuffer}>) => {
  const {kind, data} = event.data;
  let answer: Answer;
  try {
    // A legacy workbook has no ZIP directory to check; the size bound and the time limit hold.
    const verdict = kind === 'xls' ? oleVerdict(new Uint8Array(data)) : checkPackage(new Uint8Array(data));
    if (verdict !== 'ok') answer = {ok: false, reason: verdict};
    else answer = {ok: true, value: kind === 'docx' ? await docx(data) : xlsx(data)};
  } catch (error) {
    answer = {ok: false, reason: error instanceof TooLarge || error instanceof RangeError ? 'large' : 'malformed'};
  }
  (self as unknown as Worker).postMessage(answer);
};
