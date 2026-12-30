// Tailorbird resume layout: formatting only, no personal details.
//
// Usage: node src/tailorbird/resume_layout.js <content.json> <output.docx>
//
// All content comes from the JSON file (see profile/resume_base.example.json):
// {
//   "name": "...",
//   "contact": ["City, ST", "phone", "email", "linkedin", "github"],
//   "summary": "...",
//   "education": [{ "school": "...", "location": "...", "dates": "...",
//                   "degree": "...", "coursework": "..." }],
//   "experience": [{ "company": "...", "role": "...", "dates": "...", "bullets": ["..."] }],
//   "projects": [{ "name": "...", "tech": "...", "bullets": ["...", "..."] }],
//   "skills": [{ "label": "...", "value": "..." }],
//   "layout": { "size": 20, "margin": 620, "gap": 0 }      (optional)
// }
//
// Layout knobs (half-points / twips) can also be set with the SZ, MARGIN and GAP
// environment variables; the JSON "layout" values win. GAP adds vertical space
// between blocks so the page can be filled with no bottom gap.

const fs = require("fs");
const {
  Document, Packer, Paragraph, TextRun, AlignmentType, TabStopType, BorderStyle,
  LevelFormat, convertInchesToTwip,
} = require("docx");

const HEADINGS = {
  summary: "Professional Summary",
  education: "Education",
  experience: "Experience",
  projects: "Technical Projects",
  skills: "Technical Skills",
};

function build(content) {
  const L = content.layout || {};
  const FONT = L.font || "Calibri";
  const SZ = L.size ?? parseInt(process.env.SZ || "20", 10);
  const MARGIN = L.margin ?? parseInt(process.env.MARGIN || "620", 10);
  const GAP = L.gap ?? parseInt(process.env.GAP || "0", 10);
  const RIGHT = 12240 - 2 * MARGIN;
  const headings = { ...HEADINGS, ...(content.headings || {}) };

  const run = (text, extra = {}) => new TextRun({ text, size: SZ, font: FONT, ...extra });

  const header = (t) => new Paragraph({
    spacing: { before: 110 + GAP, after: 40 },
    border: { bottom: { style: BorderStyle.SINGLE, size: 6, color: "000000", space: 1 } },
    children: [new TextRun({ text: t.toUpperCase(), bold: true, size: 23, font: FONT })],
  });

  // Bold left text, optional italic continuation, right-aligned text at the margin.
  const lineLR = (left, right, opts = {}) => new Paragraph({
    spacing: { before: opts.before ?? (40 + GAP / 2), after: 0 },
    tabStops: [{ type: TabStopType.RIGHT, position: RIGHT }],
    children: [
      run(left, { bold: true }),
      ...(opts.leftItalic ? [run(opts.leftItalic, { italics: true })] : []),
      run("\t" + (right || ""), { bold: !!opts.rightBold, italics: !opts.rightBold }),
    ],
  });

  const plain = (runs, before = 0) => new Paragraph({
    spacing: { before, after: 0 },
    children: runs.map((r) => (typeof r === "string" ? run(r) : run(r.text, r))),
  });

  const bullet = (t) => new Paragraph({
    numbering: { reference: "b", level: 0 },
    spacing: { before: 10 + GAP / 3, after: 0 },
    children: [run(t)],
  });

  const skill = (label, val) => new Paragraph({
    spacing: { before: 10 + GAP / 3, after: 0 },
    children: [run(label + ": ", { bold: true }), run(val)],
  });

  const c = [];
  c.push(new Paragraph({
    alignment: AlignmentType.CENTER, spacing: { after: 20 },
    children: [new TextRun({ text: content.name || "", bold: true, size: 32, font: FONT })],
  }));
  c.push(new Paragraph({
    alignment: AlignmentType.CENTER, spacing: { after: 0 },
    children: [new TextRun({ text: (content.contact || []).filter(Boolean).join(" | "), size: 19, font: FONT })],
  }));

  if (content.letter) {
    // Cover letter: date, greeting, body paragraphs, closing. Plain paragraphs, no headings.
    const Lt = content.letter;
    const para = (t, before) => new Paragraph({ spacing: { before, after: 0, line: 276 }, children: [run(t)] });
    if (Lt.date) c.push(para(Lt.date, 360));
    if (Lt.greeting) c.push(para(Lt.greeting, 240));
    for (const t of Lt.paragraphs || []) c.push(para(t, 200));
    for (const [i, t] of (Lt.closing || []).entries()) c.push(para(t, i === 0 ? 280 : 0));
  }

  if (content.intro) c.push(plain([content.intro], 120));

  if (content.summary) {
    c.push(header(headings.summary));
    c.push(plain([content.summary], 30));
  }

  if ((content.education || []).length) {
    c.push(header(headings.education));
    for (const e of content.education) {
      c.push(lineLR(e.location ? `${e.school}, ` : e.school, e.dates, { leftItalic: e.location }));
      if (e.degree) c.push(plain([e.degree]));
      if (e.coursework) c.push(plain([{ text: "Relevant Coursework: ", bold: true }, e.coursework]));
    }
  }

  if ((content.experience || []).length) {
    c.push(header(headings.experience));
    for (const x of content.experience) {
      c.push(lineLR(x.role ? `${x.company}, ` : x.company, x.dates, { leftItalic: x.role }));
      for (const b of x.bullets || []) c.push(bullet(b));
    }
  }

  if ((content.projects || []).length) {
    c.push(header(headings.projects));
    for (const p of content.projects) {
      c.push(lineLR(p.name, p.tech));
      for (const b of p.bullets || []) c.push(bullet(b));
    }
  }

  if ((content.skills || []).length) {
    c.push(header(headings.skills));
    for (const s of content.skills) c.push(skill(s.label, s.value));
  }

  return new Document({
    numbering: {
      config: [{
        reference: "b",
        levels: [{
          level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT,
          style: { paragraph: { indent: { left: convertInchesToTwip(0.2), hanging: convertInchesToTwip(0.13) } } },
        }],
      }],
    },
    styles: { default: { document: { run: { font: FONT, size: SZ } } } },
    sections: [{
      properties: {
        page: { size: { width: 12240, height: 15840 }, margin: { top: 460, bottom: 400, left: MARGIN, right: MARGIN } },
      },
      children: c,
    }],
  });
}

if (require.main === module) {
  const [input, output] = process.argv.slice(2);
  if (!input || !output) {
    console.error("Usage: node resume_layout.js <content.json> <output.docx>");
    process.exit(2);
  }
  const content = JSON.parse(fs.readFileSync(input, "utf8"));
  Packer.toBuffer(build(content)).then((buf) => {
    fs.writeFileSync(output, buf);
    console.log(output);
  });
}

module.exports = { build };
