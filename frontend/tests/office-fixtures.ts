/* Word and Excel test files, made from their parts at test time. No real document,
 * company data, or network address is used; example.test names never resolve. */
import JSZip from 'jszip';
import {crc32, deflateSync} from 'node:zlib';
import {read, write} from 'xlsx';

export const DOCX_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
export const XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
export const XLS_TYPE = 'application/vnd.ms-excel';
export const REMOTE_IMAGE = 'https://images.example.test/tracker.png';
// A 48 x 32 blue PNG.
function png(width = 48, height = 32) {
  const chunk = (kind: string, data: Buffer) => {
    const body = Buffer.concat([Buffer.from(kind, 'latin1'), data]), out = Buffer.alloc(12 + data.length);
    out.writeUInt32BE(data.length, 0); body.copy(out, 4); out.writeUInt32BE(crc32(body), 8 + data.length);
    return out;
  };
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0); header.writeUInt32BE(height, 4); header.set([8, 2, 0, 0, 0], 8);
  const row = Buffer.concat([Buffer.from([0]), Buffer.from(Array.from({length: width}, () => [40, 110, 200]).flat())]);
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk('IHDR', header),
    chunk('IDAT', deflateSync(Buffer.concat(Array.from({length: height}, () => row)))), chunk('IEND', Buffer.alloc(0))]);
}
const PNG = png();

const W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
  + 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
  + 'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
  + 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
  + 'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"';
const REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships';
const escape = (text: string) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

const para = (text: string, style = '', props = '') =>
  `<w:p><w:pPr>${style ? `<w:pStyle w:val="${style}"/>` : ''}${props}</w:pPr><w:r><w:t xml:space="preserve">${escape(text)}</w:t></w:r></w:p>`;
const item = (text: string, num: number) => para(text, '', `<w:numPr><w:ilvl w:val="0"/><w:numId w:val="${num}"/></w:numPr>`);
const cell = (text: string) => `<w:tc><w:p><w:r><w:t>${escape(text)}</w:t></w:r></w:p></w:tc>`;
const picture = (blip: string, description: string) => `<w:p><w:r><w:drawing><wp:inline><wp:extent cx="457200" cy="304800"/>`
  + `<wp:docPr id="1" name="Picture" descr="${escape(description)}"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">`
  + `<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="picture.png" descr="${escape(description)}"/><pic:cNvPicPr/></pic:nvPicPr>`
  + `<pic:blipFill>${blip}</pic:blipFill><pic:spPr/></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>`;
const link = (id: string, text: string) => `<w:p><w:hyperlink r:id="${id}"><w:r><w:t>${escape(text)}</w:t></w:r></w:hyperlink></w:p>`;

const STYLES = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles ${W}>`
  + '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
  + '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
  + '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
  + '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/></w:style></w:styles>';
const NUMBERING = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering ${W}>`
  + '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/></w:lvl></w:abstractNum>'
  + '<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl></w:abstractNum>'
  + '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num><w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num></w:numbering>';

async function pack(files: Record<string, string | Buffer>) {
  const zip = new JSZip();
  for (const [name, data] of Object.entries(files)) zip.file(name, data);
  return zip.generateAsync({type: 'nodebuffer', compression: 'DEFLATE'});
}

function docxParts(body: string, relations: string, extra: Record<string, string | Buffer> = {}) {
  return {
    '[Content_Types].xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
      + '<Default Extension="png" ContentType="image/png"/>'
      + '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
      + '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
      + '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/></Types>',
    '_rels/.rels': `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`
      + `<Relationship Id="rId1" Type="${REL}/officeDocument" Target="word/document.xml"/></Relationships>`,
    'word/_rels/document.xml.rels': `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`
      + `<Relationship Id="rIdStyles" Type="${REL}/styles" Target="styles.xml"/><Relationship Id="rIdNumbering" Type="${REL}/numbering" Target="numbering.xml"/>`
      + relations + '</Relationships>',
    'word/document.xml': `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document ${W}><w:body>${body}</w:body></w:document>`,
    'word/styles.xml': STYLES, 'word/numbering.xml': NUMBERING, ...extra,
  };
}

/** A normal document: a title, headings, lists, a table, styled text, an embedded image and a link. */
export function normalDocx() {
  const body = para('Quarterly report', 'Title') + para('Overview', 'Heading1')
    + '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">Bold words </w:t></w:r><w:r><w:rPr><w:i/></w:rPr><w:t xml:space="preserve">and italic words </w:t></w:r>'
    + '<w:r><w:rPr><w:u w:val="single"/></w:rPr><w:t>and underlined words.</w:t></w:r></w:p>'
    + para('Text that looks like markup: <script>window.injected = true</script><img src=x onerror="window.injected = true">')
    + item('First point', 1) + item('Second point', 1) + item('Step one', 2) + item('Step two', 2)
    + para('Figures', 'Heading2')
    + '<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/><w:gridCol/></w:tblGrid>'
    + `<w:tr>${cell('Region')}${cell('Total')}</w:tr><w:tr>${cell('North')}${cell('1,200')}</w:tr><w:tr>${cell('South')}${cell('950')}</w:tr></w:tbl>`
    + picture('<a:blip r:embed="rIdImage"/>', 'Blue square')
    + link('rIdSite', 'Project site') + link('rIdScript', 'Script link');
  const relations = `<Relationship Id="rIdImage" Type="${REL}/image" Target="media/square.png"/>`
    + `<Relationship Id="rIdSite" Type="${REL}/hyperlink" Target="https://www.example.test/project" TargetMode="External"/>`
    + `<Relationship Id="rIdScript" Type="${REL}/hyperlink" Target="javascript:window.injected=true" TargetMode="External"/>`;
  return pack(docxParts(body, relations, {'word/media/square.png': PNG}));
}

/** A document whose images are linked from a remote address, and one that names a remote image as embedded. */
export function remoteImageDocx() {
  const body = para('Linked images', 'Heading1') + picture('<a:blip r:link="rIdRemote"/>', 'Remote tracker')
    + picture('<a:blip r:embed="rIdRemoteEmbed"/>', 'Remote embed') + para('The end.');
  const relations = `<Relationship Id="rIdRemote" Type="${REL}/image" Target="${REMOTE_IMAGE}" TargetMode="External"/>`
    + `<Relationship Id="rIdRemoteEmbed" Type="${REL}/image" Target="${REMOTE_IMAGE}?embed" TargetMode="External"/>`;
  return pack(docxParts(body, relations));
}

/** A document with a part that unpacks to more than the bound; it packs small. */
export function packedLargeDocx() {
  return pack(docxParts(para('Small text'), '', {'word/padding.xml': Buffer.alloc(110 * 1024 * 1024, 32)}));
}

export type SheetSpec = {name: string; hidden?: boolean; rows: string; merges?: string[]; ref?: string};
const x = (ref: string, text: string) => `<c r="${ref}" t="inlineStr"><is><t>${escape(text)}</t></is></c>`;
const n = (ref: string, value: number, style = 0) => `<c r="${ref}"${style ? ` s="${style}"` : ''}><v>${value}</v></c>`;

export function workbook(sheets: SheetSpec[]) {
  const files: Record<string, string> = {
    '[Content_Types].xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
      + '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
      + '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
      + sheets.map((_, i) => `<Override PartName="/xl/worksheets/sheet${i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`).join('')
      + '</Types>',
    '_rels/.rels': `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`
      + `<Relationship Id="rId1" Type="${REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>`,
    'xl/workbook.xml': `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="${REL}"><sheets>`
      + sheets.map((sheet, i) => `<sheet name="${escape(sheet.name)}" sheetId="${i + 1}"${sheet.hidden ? ' state="hidden"' : ''} r:id="rId${i + 1}"/>`).join('')
      + '</sheets><calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>',
    'xl/_rels/workbook.xml.rels': `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`
      + sheets.map((_, i) => `<Relationship Id="rId${i + 1}" Type="${REL}/worksheet" Target="worksheets/sheet${i + 1}.xml"/>`).join('')
      + `<Relationship Id="rIdStyles" Type="${REL}/styles" Target="styles.xml"/></Relationships>`,
    'xl/styles.xml': '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
      + '<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.00"/></numFmts>'
      + '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts><fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
      + '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
      + '<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
      + '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
      + '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
      + '<xf numFmtId="10" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs></styleSheet>',
  };
  sheets.forEach((sheet, i) => {
    files[`xl/worksheets/sheet${i + 1}.xml`] = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
      + `<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="${REL}">`
      + (sheet.ref ? `<dimension ref="${sheet.ref}"/>` : '') + `<sheetData>${sheet.rows}</sheetData>`
      + (sheet.merges?.length ? `<mergeCells count="${sheet.merges.length}">${sheet.merges.map(ref => `<mergeCell ref="${ref}"/>`).join('')}</mergeCells>` : '')
      + '</worksheet>';
  });
  return pack(files);
}

/* A budget with formulas whose stored values differ from what a calculation would give, so a
 * recalculation would show. The workbook also asks for a full calculation on load. */
export const BUDGET_ROWS = `<row r="1">${x('A1', 'Item')}${x('B1', 'Amount')}${x('C1', 'Due')}${x('D1', 'Share')}</row>`
  + `<row r="2">${x('A2', 'Rent')}${n('B2', 1234.5, 2)}${n('C2', 46037, 1)}${n('D2', 0.25, 3)}</row>`
  + `<row r="3">${x('A3', 'Power')}${n('B3', 100, 2)}</row>`
  + `<row r="4">${x('A4', 'Total')}<c r="B4" s="2"><f>SUM(B2:B3)</f><v>999</v></c></row>`
  + `<row r="5">${x('A5', 'Lookup')}<c r="B5" t="str"><f>WEBSERVICE("https://data.example.test/rate")</f><v>stored answer</v></c>`
  + `<c r="C5" t="e"><f>1/0</f><v>#DIV/0!</v></c></row>`
  + `<row r="6">${x('A6', 'Merged note across three columns')}</row>`
  + `<row r="7">${x('A7', '<b onclick="window.injected=true">not markup</b>')}</row>`;

export function budgetWorkbook() {
  return workbook([
    {name: 'Budget', rows: BUDGET_ROWS, merges: ['A6:C6'], ref: 'A1:D7'},
    {name: 'Summary', rows: `<row r="1">${x('A1', 'Summary sheet')}${n('B1', 42)}</row>`},
    {name: 'Archive', hidden: true, rows: `<row r="1">${x('A1', 'Old rows')}</row>`},
  ]);
}

export function largeWorkbook(rows = 12000, sheets = 60) {
  const many = Array.from({length: rows}, (_, r) => `<row r="${r + 1}">${n(`A${r + 1}`, r + 1)}${x(`B${r + 1}`, `Row ${r + 1}`)}</row>`).join('');
  return workbook([{name: 'Big', rows: many, ref: `A1:B${rows}`},
    ...Array.from({length: sheets - 1}, (_, i) => ({name: `Sheet ${i + 2}`, rows: `<row r="1">${x('A1', `Sheet ${i + 2}`)}</row>`}))]);
}

/** A file that starts like a ZIP package and is not one. */
export const corruptFile = () => Buffer.concat([Buffer.from('PK\x03\x04'), Buffer.from('this is not a real package '.repeat(40))]);

/** The budget workbook saved as a legacy Excel 97-2003 (BIFF8) file. */
export async function budgetXls() {
  return write(read(await budgetWorkbook(), {type: 'buffer'}), {bookType: 'biff8', type: 'buffer'}) as Buffer;
}
