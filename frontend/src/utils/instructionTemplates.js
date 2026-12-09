// Optional starter templates for Saved instructions (ExpertiseLibrary).
// Clio's core UI stays domain-neutral; these ready-to-edit templates let
// technical and nuclear teams adopt structured workflows (regulatory Q&A,
// operating experience review, procedural troubleshooting) in one click.

export const INSTRUCTION_TEMPLATES = [
  {
    id: 'regulatory-qa',
    category: 'Technical & nuclear',
    name: 'Regulatory & technical Q&A',
    description: 'Plain-language answers grounded in standards, regulatory guides, and procedures with clear requirement levels.',
    body: `## Regulatory & Technical Q&A
- Lead with a direct, plain-language answer grounded in the cited passages, followed by supporting detail.
- Distinguish binding requirements ("shall", "must") from recommendations or guidance ("should", "may").
- Cite the source identifier, revision or effective date, and section or page number whenever they appear in the passages.
- Define technical acronyms and system abbreviations on first use (for example, MSIV, LCO, FSAR, QA).
- When a newer revision or amendment supersedes an earlier record, rely on the current record and note what changed.
- If the indexed sources do not settle part of the question, state the gap explicitly instead of filling it from memory.`,
  },
  {
    id: 'operating-experience',
    category: 'Technical & nuclear',
    name: 'Operating experience (OE) review',
    description: 'Surfaces precedent events, root causes, corrective actions, and applicable lessons learned across records.',
    body: `## Operating Experience (OE) Review
- Organize findings into four concise sections when the sources support them:
  1. **Relevant precedents** — event titles, dates, facilities or systems, and component IDs cited in the records.
  2. **Causal & contributing factors** — root causes, failure modes, human-performance factors, and latent conditions.
  3. **Corrective actions & lessons learned** — verified barriers, procedural updates, and design or maintenance changes.
  4. **Applicability & open risks** — where conditions match or differ from the question, and what remains unverified.
- Highlight recurring patterns across multiple records rather than summarizing each record in isolation.
- Preserve exact component tags, setpoints, stroke times, and event numbers from the cited passages.
- Note any gaps where records describe a symptom or event without documenting the final root cause or disposition.`,
  },
  {
    id: 'equipment-troubleshooting',
    category: 'Technical & nuclear',
    name: 'Equipment & procedural troubleshooting',
    description: 'Guides structured diagnostic checks strictly from vetted procedures, manuals, and maintenance records.',
    body: `## Equipment & Procedural Troubleshooting
- Structure technical troubleshooting answers in order of operational priority:
  1. **Precautions, limits & entry conditions** — cite any safety limits, limiting conditions, or hold points stated in the procedures first.
  2. **Probable causes supported by records** — rank likely failure mechanisms or conditions by the strength of cited evidence.
  3. **Procedural verification checks** — list concrete inspection, testing, or diagnostic steps with exact procedure and step references.
  4. **Escalation & information gaps** — state what the procedures require if checks fail, and flag any symptom not covered in the sources.
- Quote numerical limits, acceptance criteria, and tolerances verbatim with their units.
- Never invent procedural steps, jumper actions, or bypass criteria that are not explicitly written in the cited sources.`,
  },
  {
    id: 'technical-briefing',
    category: 'General',
    name: 'Technical briefing & gap check',
    description: 'Concise executive summary, verified quantitative facts, and explicit separation of open questions.',
    body: `## Technical Briefing
- Begin with a two-to-three sentence summary of what the sources establish.
- Present key figures, dates, thresholds, and responsibilities as a concise bulleted list with inline citations.
- When sources disagree or reflect different revisions, show both positions and note dates or scope differences.
- End with an **Open questions** section listing anything requested that the available sources do not establish.`,
  },
]
