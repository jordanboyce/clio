# Library: what each source is, and how your sources connect

**Library** (in the ribbon, or `G` then `L`; under *More* on a phone) answers
two questions about a collection, whatever it holds: **what is each source**
(its title, authors, year, or the details its front matter gives), and **how
do the sources connect** (what each cites, what each links to, and what links
back). It has two views for that, and two more for papers:

- **Catalog** — one record per source, showing its classification badge, summary/front matter, and connections. Non-academic PDFs, Word docs, slide decks, and notes stay clean `document` records without missing-author or citation noise; scholarly papers and books (detected by printed DOI/ISBN/arXiv, venue, references, or abstract+authors) unlock paper metadata automatically.
- **Map** — one graph of both kinds of connection: citations between papers, and links between notes and pages (Markdown and wiki links, and front-matter values that name another source, such as `reports_to`). See [Links between sources](#links-between-sources).
- **Paper tools (`Screen`, `Reviews`, `Cite & check`)** — shown automatically when the collection holds scholarly papers or books, and otherwise tucked behind the **Paper tools** toggle in the header so ordinary document collections stay calm and uncluttered.

For papers and books it was built around requests from lab researchers:

| Request | What the Library does |
|---|---|
| "Is this worth my time? Does it actually contain what I need?" | **Screening**: screen one source, or **Screen** the library, against a question. Each source gets a verdict (*worth reading*, *partly relevant*, *not about this*, *can't tell from the text*) backed by quotes from it, plus the passages where it discusses the question. |
| "Rename downloads to something descriptive (or their document title)" | **Rename to descriptive names** (and **Rename from titles** for notes/documents) builds filenames from the source's actual document title, report number, organization, authors and year — with one-click presets (`{title}`, `{report_number} - {title}`, `{year} - {authors} - {title}`). Preview first, undo per source or all at once. |
| "Download everything it cites and links to" | A source's **References** lists every entry of its reference lists (a book's per-chapter lists and bibliography included) and every link in its text. **Download…** fetches open copies (arXiv, open-access PDFs) into the collection; references you already have are marked *In your library*. |
| "A visual map of my library and its abstracts" | **Citation map** lays out who cites whom (including technical reports citing each other by report number), plus the works several of your sources cite that you don't have yet. Click a card to read its abstract. |
| "Prepare a review while I sleep" | **Reviews** schedules brief or thorough reviews for many sources ("start at 01:00"), runs them on the server, and leaves an unread queue to skim in the morning. |
| "Cite it properly, and catch what the AI got wrong" | **Cite & check** formats citations in APA, Chicago, MLA, IEEE or Harvard from each source's own record, with the printed page number, and exports BibTeX, RIS or CSL-JSON (plus CSV reading-list export from Sources). **Check a draft** finds every quotation in its source, word for word, and flags altered quotes, wrong pages, citations to nothing, and unused references. |

## Your selection is the scope

The checkboxes in the Sources panel and the ones in the Library's paper list are the
**same selection** that Ask and Find use. When sources are selected, every
action here works on them only: analyzing, screening, renaming, reviews and
the citation map. A bar at the top says how many are selected, with *Clear
selection* to go back to the whole collection. Spreadsheets and code files in
a selection are ignored here.

## Papers, technical reports and books

Each source is read as an **article**, a **report** (one printing a technical
report identifier such as `NUREG/CR-…`, `INL/EXT-…`, `EPRI …`, `NEI …`,
`ORNL/TM-…`, `SAND…`, `PNNL-…`, `LA-UR-…`, `DOE/…`, `IAEA-TECDOC-…`,
`NIST SP …`, or an NRC ADAMS `ML…` accession number), or a **book** (one that
prints an ISBN or runs to 80 pages or more). Technical reports keep their
printed report number, revision (`Rev. 2`), and issuing organization with full
provenance, and cross-link automatically when another source cites that report
number. For a book:

- the title comes from the first page that has one (after a blank cover or a
  half-title), the authors from a *by …* line under it;
- the year is the latest on the copyright page — the edition in hand;
- the ISBN (checksum-verified) is looked up in **Open Library** for the
  canonical title, authors, year and publisher, used only if that title is
  printed in the front matter;
- with no abstract, the opening of the **Preface**, **Foreword** or
  **Introduction** is shown instead, quoted, and labelled *Opening — there is
  no abstract*. It is never presented as an abstract;
- references are read from every chapter's list and the bibliography (running
  heads and the index are not mistaken for entries);
- a thorough review of a long book reads parts spread evenly from beginning to
  end and says how much it read.

A Markdown source takes its title from its front matter (`title:`), else its
first heading; its authors, date and summary also come from its front matter
when it has them.

## Links between sources

A folder of Markdown notes, a docs site or a set of job descriptions already
says how its files relate. When the Library reads a source it keeps every link
written in it, by fixed rules and never by a model:

| Written as | Kind | Says |
|---|---|---|
| `[Engineering Manager](engineering-manager.md)`, `[x][ref]` | Markdown link | *links to* |
| `[[Head of Security]]`, `[[Head of Security\|the CISO]]` | wiki link | *links to* |
| `<a href="policy-4.html">` in an HTML file | HTML link | *links to* |
| `reports_to: Engineering Manager` in front matter | relation | *reports to* (the key, as words) |

Each link is matched to a source of the collection **by file name** (a folder
upload flattens `security/head-of-security.md` to
`security_head-of-security.md`, and a link to either finds it), **by title**,
or **by an alias** (`aliases:` in its front matter). A front-matter value must
name a source's title or file exactly, or be written as a wiki link
(`reports_to: "[[Head of Security]]"`); `department: Security` never matches
*head-of-security.md* by a word in its name. A front-matter key becomes a
**relation** only once one of its values names a source; until then
`department` and `location` are details, shown in the record and offered as
filters and map colours.

Links in code blocks, links to web addresses and links within the same page
are not kept. A link that names a file the collection does not have is shown
as a **missing file**, on the source and on the map, so a broken link is easy
to fix; a front-matter value that names nothing here (*VP of Technology*) is
drawn as a name only.

On a source, **Details** lists its front matter (a value that names another
source opens it), **Links to** groups its links by what they say, and
**Linked from** lists the sources that link to it. In the Sources list each
note shows its first details and *links to N · linked from M*; a filter picks
sources by a detail (*Department: Platform*), and *links to missing files*
lists the ones with broken links.

The front matter is read by a small parser of its own (YAML `---` or TOML
`+++` blocks: keys, strings and lists) rather than a YAML library, which would
expand aliases in an uploaded file without limit.

## Why you can trust what it shows

The worry researchers raise first is fabrication: a summary that sounds right
but says something the source never said. The Library is built so that cannot
pass silently.

**Metadata is never written by a model.** Title, authors, year, DOI, ISBN,
abstract and references are read from the source's own text by fixed rules,
or come from a catalogue (OpenAlex, Crossref, arXiv, Open Library) looked up
by an identifier **printed in the source**. A catalogue record is used only
if its title is printed where the source's own title is (page one of an
article, the front matter of a book); a title search for a reference is
accepted only if the found title is printed in that reference. Anything the
rules cannot find stays empty, and *Where these details came from* names the
origin and page of every field.

**Every statement a model makes must quote the source.** Verdicts and reviews
are produced from the source's own numbered passages. The model must attach
to each statement an exact quote and the passage it came from. Clio then
checks each quote against the passage text before keeping the statement:

- extraction noise (hyphenation, ligatures, curly quotes, a dropped letter) is
  tolerated;
- a changed number (`23%` quoted as `32%` or `2.3%`) or a dropped or added
  negation (*did not recover* quoted as *did recover*) is not;
- a quote from a passage the model was not shown counts as made up.

Statements that fail are removed and counted ("2 statements were left out
because their quote was not found in the source"). A positive verdict with no
surviving quote becomes *can't tell from the text*. Each kept statement links
to its page.

**The map draws only what references support.** An edge needs the same DOI,
the same arXiv id, or the cited source's full title printed in the reference,
and says which.

**Reviews say how much they read**: how many passages and which pages.

What this does not guarantee: a quote can be real and still be taken out of
context. The quotes and page links are there so you can check in seconds.

## Citing, and checking what a draft cites

Citing correctly is where AI writing most often fails: a quote with one word
changed, the right author on the wrong page, a reference to a paper nobody
wrote. **Cite & check** (the fourth Library view; *Cite & check a draft* in
the command palette) is built so that cannot pass unnoticed, and so that none
of it needs the text to leave the server.

**Citations from the record, not from a model.** Every citation is assembled
on the server from the source's record (the same fields *Where these details
came from* accounts for) in **APA 7, Chicago author-date, MLA 9, IEEE or
Harvard**, and exports as **BibTeX, RIS or CSL-JSON** for Zotero, EndNote,
Mendeley, JabRef or LaTeX. Nothing is looked up to format it. A field the
record lacks is never filled in: the citation says *n.d.* for a missing year,
cites an authorless source by its title, and lists what is *missing* so it can
be added. The library marks such sources (*cite: no year*).

- **Printed page numbers.** A PDF's third page may be page 1186 of the journal.
  Analysis reads the page numbers printed in running heads and footers and,
  when at least three pages and most numbered pages agree on one offset,
  citations give the printed page (*p. 1186*) while links still open the
  file's page. A year in a header or a figure number does not count.
- **Internal sources.** A report, memo or procedure has no DOI or URL. Its
  citation can say where it is kept (*Internal document, collection “Plant
  reports”, file itl-0042.pdf*), so a reviewer inside the organization can
  find it; switch this off for a citation going outside. An organization can
  be the author: type it in braces, `{Idaho Test Laboratory}`, or use the
  *Organization* field.

**Correct details.** *Correct details* (in a source's *Cite* section, for
editors) edits the type (article, book, chapter, report, thesis, web page,
dataset, other), title, authors, year, journal or book title, editors, volume,
issue, pages, edition, publisher, place, report number, organization, DOI,
ISBN and URL. DOIs, ISBN check digits, years and URLs are validated. What a
person types is labelled *Corrected by hand* with who entered it, is kept
through every later *Read again*, and *use what was read* puts back the value
analysis found. A corrected title or DOI also reconnects references on the
citation map.

**Where you cite.**

- A source's panel: the reference in the chosen style, the in-text citation,
  *Copy reference* (with italics when pasted into Word or Google Docs), *Copy
  in-text*, and *Export*.
- Every verified quote in a verdict or a review: **Cite** copies the quote with
  its in-text citation and reference.
- Ask: **Copy with citations** turns an answer's `[Source N]` markers into
  real in-text citations, page included, and appends a reference list.
- *Reference list* in Cite & check: the selection (or the collection),
  formatted, with *Copy all* and *Export*.

The style is chosen once and remembered in the browser.

**Check a draft.** Paste a draft, a report section or an answer an AI wrote,
and press *Check*. The draft is checked against the selected sources (or the
whole collection) and is not saved.

| What | How it is checked |
|---|---|
| Quotations (“…” of 15+ characters) | Looked for word for word, with the matcher reviews use: extraction noise passes; a changed number or a dropped *not* does not. A quote close to the source but altered is shown beside what the source says and how it differs. A quote found in another source, on another page than the one cited, or with no citation, is flagged with the citation it should have. A direct quote with no page is flagged. |
| Citations | Author-date, parenthetical or narrative — *(Okafor et al., 2021, p. 4)*, *Okafor and Hale (2021)*, *(see Okafor 2021; Hale 2018)*, *(p. 4)* after a named author — MLA *(Okafor 4)*, and numbered *[3]*, *[1–3]* through the draft's reference list. Each is matched to a source by author surnames and year (*2021a/b* told apart by title). No match, several matches, or the author with another year is flagged. |
| Reference list (under a *References*, *Bibliography* or *Works Cited* heading) | Each entry is matched by DOI, full title or first author and year. Entries never cited, citations missing from the list, and a year that differs from the source are flagged. |
| Cited sentences | The passages of the cited source that best match the sentence, to check in seconds. With *Judge cited claims with the model*, a verdict (supported, partly, not supported, not addressed), shown only when the model's quote is found in the passage it names; otherwise it is *could not be confirmed*. The model sees the cited sentences and the cited source's passages, nothing else. |
| Uncited sentences | A sentence with no citation that shares most of its key terms with a passage here gets that passage suggested, with the citation to add. |

Results show the draft with each sentence underlined by its worst finding
(red: fix, amber: check, blue: note, green: verified); click one to see its
findings. Below, the reference list of the sources the draft cites, in the
chosen style.

What it does not do: it does not judge whether a paraphrase is fair (read the
passages it shows, or ask the model), and it checks only against sources in
this collection. A citation of a work that is not here is reported as not
checkable, never as wrong.

## The map

Each source is a dot, sized by how many citations and links connect it, laid out by a
live force simulation in the spirit of graph tools such as Obsidian — and
built for a research library: it also shows the works your sources cite that
you don't have, and it can color every source by its screening verdict, so
the map shows what is worth reading next. A line means one cites or links
to the other (turn on *Arrows* to see which way); a dashed line leads to a
cited work or a linked file the collection lacks. A linked file that is not in
the collection is drawn in the warning colour; a name from front matter that
no source has is drawn hollow.

For notes and pages the panel says what links to a source and what it links
to, each with what the link says (*reports to*), and the overview lists the
sources linked to most and the files linked but missing.

- **Hover** a dot to light its citations and name its neighbours; everything
  else fades. **Click** it and the side panel says what it is and *why it
  matters here*, in plain words: how many of your sources cite it, whether it
  is among the most cited, whether it bridges groups that otherwise cite
  different work, and, for a work you lack, that it is a likely next read.
  Below that are its abstract and what it cites and is cited by.
  **Double-click** to open the source. Drag dots to rearrange; scroll to
  zoom. Titles appear as you zoom in. On a phone the panel rises from the
  bottom as a sheet and the selected dot stays in view above it.
- **Only its links** (from the panel) shows one source and what is within one,
  two or three citations of it — the depth slider in the bar at the top.
- **Graph settings** (the button at the top right), in four sections:
  - *Filters* — search by title words, an author's surname or a year
    (`okafor 2021`; Enter jumps to the first match); *Cited works you don't
    have*, and how many of your sources must cite one before it is drawn;
    *Missing files and named targets*, what links name that is not a source
    here; *Unconnected sources*, the ones with no citation or link either way.
  - *Color* — by type (papers, books, sources outside the selection, works
    not in the collection, missing files); by a **detail** from the front
    matter (*department*, *level*), when two or more sources share one; by **relevance**, the verdicts from *Screen* for a
    question you choose (worth reading, partly relevant, can't tell, not about
    this, not screened yet); by publication year; or none.
  - *Display* — arrows, the zoom at which titles appear, dot size, line
    thickness.
  - *Layout* — center force, repel force, link force, link distance.
  Settings are remembered in your browser; *restore defaults* resets them.
- With a selection, a source of the collection outside it appears as *in the
  collection, not selected*; a cited work with an open copy can be downloaded
  from its card.
- The ribbon's *Library map* item (off by default; switch it on in
  *Customize the ribbon*) opens the Library straight on the map. On the
  ribbon one item is lit at a time: the map's own item when it is shown,
  otherwise the Library's.

### Key papers, people and concepts

The map's overview panel also says which papers, authors and concepts hold
the collection together. The method is Healy's "Using Metadata to Find Paul
Revere": a few structural measures on who cites whom, who writes with whom and
which concepts appear together find the *brokers*, the items that link groups
that would otherwise be apart.

- **Papers that bridge groups** lists the papers that link groups of sources
  that otherwise cite different work. Each one names the groups it links and
  the citations that show it; click one to find it on the map. *Show the
  links* says in words how much it bridges (the share of shortest citation
  paths between other works that pass through it, the measure called
  betweenness) and whether its links reach separate groups or stay inside
  one (Burt's constraint). The measures' names stay out of the panel; the
  numbers are in the API and in the line's tooltip.
- **Key people** does the same for authors, from co-authorship. Before naming
  a person as a broker, read the note on names under the list: author names
  are normalised, and a false merge of two people invents a broker.
- **Key concepts** come from capitalised phrases in the text, a heuristic, so
  cited names and words glued together in the PDF can appear among them.
- A high score describes a position in these links, not the quality of the
  work.
- When the collection is too small or too fragmented for the measures to mean
  much (under 50 nodes, 50 links or 30 sources, or less than half the nodes
  connected), the panel says so first ("Too small to rank: …"), and so does a
  selected dot's *why it matters*. Treat its lists as a starting point then,
  not a finding. Dots can be sized by *Links*, *Influence* (PageRank) or
  *Bridging* (betweenness), and colored by *Group*.

Results are cached until the collection or its analysis changes. The same
analysis is in the API (`GET /api/research/network`).

## Without a model, or offline

- Analysis, renaming, references, links, the citation map, citations and
  exports, and the draft check (all but claim verdicts) need **no model**.
- *Screening* without a model shows where the source discusses your
  question (Clio's own retrieval inside it), with no verdict.
- `OFFLINE_MODE`, or **Catalogue lookups** off in *Settings, Features*
  (`RESEARCH_LOOKUP_ENABLED=false`), turns off catalogue lookups; details then come from the source's text alone. Downloading uses
  the same link fetcher as *Add link* and is off when it is
  (`LINK_INDEXING_ENABLED=false`, offline mode).

Catalogue lookups send identifiers (DOIs, arXiv ids, ISBNs) and cited titles
to `api.openalex.org`, `api.crossref.org`, `export.arxiv.org` and
`openlibrary.org`; they never send passages. The readiness check lists them as
an outbound path.

## Using it

1. Add PDFs to a collection as usual (or download them from a source's
   references). Select some in the Sources panel to work on just those.
2. Open **Library**. Its first view shows the order of work as four steps,
   each with how far your sources have got and what it needs: *Analyzed*
   (no model), *Screened* (a model, one call per source), *Reviewed* (a
   model) and *Cite & check* (no model). Press **Analyze**. This reads each source's record
   and reference lists in the background. **Read again** re-reads sources
   analyzed by an earlier version.
3. Type what you are looking for and press **Screen** to sort by relevance,
   or open a source and screen it under *Screening*. Sources already screened
   for the same question are skipped (*Screen 4 more sources*); once all are,
   the button screens them all again.
4. **Rename to descriptive names** when the file names are unhelpful. Fields:
   `{year}`, `{authors}` (*Okafor et al*, *Hale & Ruiz*), `{first_author}`,
   `{title}`, `{venue}`, `{doi}`. Titles printed in capitals are written in
   title case.
5. In **Reviews**, press **Prepare reviews**, choose sources, depth and an
   optional question, and start now or at a time; the form says how many
   model calls it will make. Close the tab; the queue will be waiting.
   Reviews list unread first, each with its screening verdict (when it was
   written for a question) and how many statements were verified. Open one
   to read it beside the list: its one-line summary, each verified statement
   with its quote and page, then what could not be verified. *Next unread*
   moves on.
6. When writing, open **Cite & check**: pick a style, paste the draft, and
   *Check* it. Fix what is red, look at what is amber, and copy or export the
   reference list. Fill in what a source's citation is *missing* with
   *Correct details*; it stays corrected.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `RESEARCH_LOOKUP_ENABLED` | `true` | Catalogue lookups (the switch of that name in *Settings, Features*): consult OpenAlex, Crossref, arXiv and Open Library by printed identifier |
| `RESEARCH_CONTACT_EMAIL` | empty | Sent to OpenAlex/Crossref as they request (faster, politer service) |
| `RESEARCH_LOOKUP_TIMEOUT_SECONDS` | `15` | Per catalogue request |
| `LIBRARY_MAX_JOB_DOCUMENTS` | `200` | Sources one background job may cover (`RESEARCH_MAX_JOB_DOCUMENTS` before R9, still read) |
| `LIBRARY_MAX_CONCURRENT_JOBS` | `1` | Review/screening jobs running at once; the rest wait (`RESEARCH_MAX_CONCURRENT_JOBS` before R9, still read) |
| `LIBRARY_AUTO_ANALYZE` | `true` | Read each new paper's record as soon as it is indexed (a Library job; no model). `false` leaves it to Analyze |

A setting set only under its old name still works, and the server log names it at startup so it can be renamed.

## Permissions and limits

- Reading the library, the map and reviews needs read access. Analyzing,
  renaming, downloading and starting jobs need edit access; downloading also
  needs the acceptable-use acknowledgement every way of adding sources needs.
  A read-only user can still screen one source; the result is not saved.
  Citing, exporting and checking a draft need read access; correcting a
  source's details needs edit access. A draft is limited to 60,000 characters
  per check; the model judges at most 30 cited claims per check, and
  suggestions stop at 25.
- Library records live in the collection's own index database, so collection
  export/import and backups carry them.
- Analysis, screening and reviews run as background jobs in the server
  process, and jobs do not survive a restart. A restart stops a running job
  (finished sources keep their results) and drops every queued or scheduled
  one. The next time the job list is read, each of them shows as failed with
  "the server restarted while this job was running"; start it again. A job can
  be scheduled up to 48 hours ahead, so for a long wait, schedule it on a
  server you will not restart in the meantime.
- A job where some sources worked and some failed ends as *Finished with
  errors* (`done_with_errors` in the API, with a failure count). Any job that
  does not finish cleanly, including a budget stop or a cancel, shows a toast
  in the Library. Analyze on more sources than one job may cover
  (`LIBRARY_MAX_JOB_DOCUMENTS`) is split into several jobs that run in turn.
- A catalogue that times out, rate-limits or errors is reported as not
  looked up, never as "no record" or "no open copy found", and is tried
  again next time.
- Model usage from screening and reviews counts toward the daily token budget
  (`CHAT_DAILY_TOKEN_BUDGET`); a job that reaches it stops and says so.
- The rules that read titles, authors and references are heuristics tuned for
  common journal, preprint and book layouts. Unusual layouts can yield an
  empty or partial record, never an invented one. You can always type a name.

## API

The Library's routes keep the prefix `/api/research` (the tab was called Research
before R9). Since R9 the paths say *screen*, *screening* and *reviews*; the older
paths (`/assess`, `/assessments`, `/briefs`) and job kinds (`assess`, `brief`) are
still served for one release and are marked deprecated in `/docs`. Job rows report
the stored kind, `assess` for screening and `brief` for reviews. A paper carries
`review_count` and `unread_reviews` (and, from `/papers/{id}`, the lists `reviews`
and `screenings`) beside the old `briefs`, `unread_briefs`, `brief_list` and
`assessments`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/research/papers` | Library with records, counts and suggested names; each source's `form` (`paper`, `book`, `document`), `properties` (front matter), `links_out`, `linked_from` and `missing_files`; `stats` adds `forms`, `links`, `missing_files`, `property_keys` and `relation_keys` |
| GET | `/api/research/papers/{id}` | One source: provenance, references, links, cited-by, verdicts, reviews; `links_to` and `linked_from_list` for its links to and from other sources |
| POST | `/api/research/papers/{id}/analyze` | Analyze one source now |
| POST | `/api/research/analyze` | Analyze many in the background (`document_ids`, `only_new`) |
| POST | `/api/research/papers/{id}/rename` · `/restore-name` | Rename (suggested or typed name) / undo |
| POST | `/api/research/rename` | Rename many; `dry_run` previews |
| POST | `/api/research/references/resolve` | Look for open copies (catalogues) |
| POST | `/api/research/references/download` | Fetch references and links into the collection |
| GET / POST | `/api/research/graph` | The map: citation and link edges (`kind`, `says`), and with `include_external` the works cited and the files and names linked that are not sources here (`min_citations` applies to cited works; POST takes `document_ids`) |
| POST | `/api/research/papers/{id}/screen` | Screen one source against a question (model optional); old path `/assess` |
| GET | `/api/research/screening` | Saved screening verdicts for a question, ranked; old path `/assessments` |
| POST | `/api/research/jobs` | Background screening (`kind: screen`) or reviews (`kind: review`), optional `not_before` |
| GET/POST | `/api/research/jobs`, `/jobs/{id}`, `/jobs/{id}/cancel` | Job progress and cancellation |
| DELETE | `/api/research/jobs`, `/jobs/{id}` | Clear finished jobs from the list (all, or one); their reviews and verdicts stay, and a waiting or running job is refused (409) |
| GET/POST/DELETE | `/api/research/reviews`, `/reviews/{id}/read`, `/reviews/{id}` | The review queue (list under `reviews`); old paths `/briefs…` (list under `briefs`) |
| GET / DELETE | `/api/collections/{id}/outputs` (`reviews`, `reports`) | Count, or delete, everything generated from a collection, including reviews of sources since deleted |
| PATCH | `/api/research/papers/{id}/record` | Correct citation details (`changes`), or put back what was read (`revert`); edit access |
| POST | `/api/research/citations` | Citations for `document_ids` or `passages` (`[{document_id, page}]`) in a `style`; `export`: `bibtex`, `ris`, `csl-json` |
| POST | `/api/research/check-draft` | Check a `text` against the sources (`document_ids`, `style`, `suggest_uncited`, optional `provider`); read access, nothing saved |

MCP clients get the same as read-only tools: `cite_sources` (citations for
passages, with printed pages, in a style), `check_citations` (the model-free
draft check, for an agent to run on its own answer before giving it).
`get_document_metadata` also returns a source's `links`: its front matter,
what it links to and what links to it, each with what the link says, so an
agent can follow a set of notes or job descriptions the way they refer to one
another. Passage
text in `check_citations` follows the MCP profile's *source excerpts* setting.

All take `collection_id` as a query parameter. Model-backed calls take the
same provider headers as `/api/chat`.
