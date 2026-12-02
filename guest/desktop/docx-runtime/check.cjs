const {Document, Packer, Paragraph} = require('docx');
const fs = require('node:fs');

const output = process.argv[2];
if (!output) throw new Error('DOCX output path is required');
const document = new Document({sections: [{children: [
  new Paragraph('Skill runtime qualification.'),
]}]});
Packer.toBuffer(document).then(buffer => fs.writeFileSync(output, buffer));
