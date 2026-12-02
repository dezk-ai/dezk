/* The bounds of a Word or Excel preview, and a check of the file's package before a
 * parser reads it. The page and the parser worker share this module. A .docx or .xlsx file is a
 * ZIP package; its central directory says how many parts it has and how large each part is when
 * unpacked. A file over a bound is not parsed. These are application guards in the page: a
 * package can state false sizes, so the worker also has a time limit, and the browser's worker
 * and its memory limits are the boundary. */
export type OfficeKind = 'docx' | 'xlsx' | 'xls';
export const DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
export const XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
// A legacy Excel workbook is an OLE package, not ZIP; SheetJS reads it in the same worker.
export const XLS = 'application/vnd.ms-excel';
export const officeKind = (type: string): OfficeKind | null =>
  type === DOCX ? 'docx' : type === XLSX ? 'xlsx' : type === XLS ? 'xls' : null;

export const FILE_LIMIT = 20 * 1024 * 1024;       // The file, as for other previews.
export const UNPACKED_LIMIT = 200 * 1024 * 1024;  // All parts together, unpacked.
export const PART_LIMIT = 100 * 1024 * 1024;      // One part, unpacked.
export const PART_COUNT_LIMIT = 10000;
export const TIME_LIMIT = 15000;                  // Milliseconds for the worker to parse.
export const SHEET_LIMIT = 50, ROW_LIMIT = 10000, COLUMN_LIMIT = 200, CELL_TEXT_LIMIT = 2000;
export const DOCUMENT_TEXT_LIMIT = 64 * 1024 * 1024;  // Characters of converted document, images included.

export const TOO_LARGE = 'Too large to preview. Download it to open.';
export const MALFORMED = 'This file cannot be previewed.';

export type Verdict = 'ok' | 'large' | 'malformed';

const EOCD = 0x06054b50, CENTRAL = 0x02014b50;

/** The package check: 'large' over a bound, 'malformed' when it is not a readable ZIP package. */
export function checkPackage(bytes: Uint8Array): Verdict {
  if (bytes.length > FILE_LIMIT) return 'large';
  if (bytes.length < 22 || bytes[0] !== 0x50 || bytes[1] !== 0x4b || bytes[2] !== 3 || bytes[3] !== 4) return 'malformed';
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  // The end record is in the last 22 bytes plus a comment of at most 65,535 bytes.
  let end = -1;
  for (let at = bytes.length - 22; at >= Math.max(0, bytes.length - 22 - 0xffff); at--) {
    if (view.getUint32(at, true) === EOCD && at + 22 + view.getUint16(at + 20, true) === bytes.length) {end = at; break;}
  }
  if (end < 0) return 'malformed';
  const count = view.getUint16(end + 10, true), size = view.getUint32(end + 12, true), offset = view.getUint32(end + 16, true);
  // ZIP64 or a split archive: an Office file under the size bound has no need of either.
  if (count === 0xffff || size === 0xffffffff || offset === 0xffffffff) return 'large';
  if (view.getUint16(end + 4, true) !== 0 || view.getUint16(end + 6, true) !== 0) return 'malformed';
  if (count === 0 || offset + size > end) return 'malformed';
  if (count > PART_COUNT_LIMIT) return 'large';
  let at = offset, total = 0, types = false;
  for (let i = 0; i < count; i++) {
    if (at + 46 > offset + size || view.getUint32(at, true) !== CENTRAL) return 'malformed';
    const unpacked = view.getUint32(at + 24, true);
    const nameLength = view.getUint16(at + 28, true), extra = view.getUint16(at + 30, true), comment = view.getUint16(at + 32, true);
    if (at + 46 + nameLength > offset + size) return 'malformed';
    if (unpacked === 0xffffffff || unpacked > PART_LIMIT) return 'large';
    total += unpacked;
    if (total > UNPACKED_LIMIT) return 'large';
    if (nameLength === 19 && String.fromCharCode(...bytes.subarray(at + 46, at + 46 + nameLength)) === '[Content_Types].xml') types = true;
    at += 46 + nameLength + extra + comment;
  }
  return types ? 'ok' : 'malformed';
}

/** The column letters of a zero-based column number: 0 is A, 26 is AA. */
export function columnName(index: number): string {
  let name = '';
  for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26)) name = String.fromCharCode(65 + (n - 1) % 26) + name;
  return name;
}

/* What the worker answers. A document is HTML that the page rebuilds through its allowlist; a
 * workbook is plain cell text, so nothing from it is ever parsed as markup. */
export type Sheet = {
  name: string; hidden: boolean; rows: string[][]; merges: [number, number, number, number][];
  totalRows: number; totalColumns: number;
};
export type Parsed = {kind: 'docx'; html: string} | {kind: 'xlsx'; sheets: Sheet[]; totalSheets: number};
export type Answer = {ok: true; value: Parsed} | {ok: false; reason: 'large' | 'malformed'};
