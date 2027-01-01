# DockerSentinel — instructions for generating the updated minor project report

## Task for Antigravity

Prepare a submission-ready academic report on **DockerSentinel: Centralized Monitoring, Diagnosis and Recovery of Docker Containers over SSH**. Preserve the institution's approved project title wherever it is mandatory. Keep the earlier report's structure and visual style. Update its technical content to match the current checkout, including the implemented SSH dashboard and recovery workflow.

### Inputs and outputs

1. Locate the original approved Word report supplied by the student. [REPORT_CHANGELOG.md](REPORT_CHANGELOG.md) mentions `MCA461P_Minor_Project_Report_DockerSentinel_Updated.docx`. Search for that file and the earlier local-only DOCX. Use the approved original for formatting. The intermediate update is useful for its multi-host diagrams and numbering, but describes several delivered features as proposals.
2. If only a PDF is supplied, use it as a visual reference and compare the reconstructed layout page by page. If neither report is available, prepare a chapter draft using the map below and request the Word template before final pagination. The changelog records structure and revision history. It cannot establish exact margins, fonts or front matter.
3. Inspect [the project slides](docs/DockerSentinel-Phase-2-Review.pptx) and [the review template](docs/Minor-project-Phase-2-Review.pptx) for course terminology. Verify names, register numbers, supervisor, institution, date and course code against the approved report. Flag conflicts for the student. Preserve official certificate wording, original signatures and dates. Leave missing fields marked for review.
4. Work on a copy. Deliver `DockerSentinel_MultiHost_Report.docx`, a matching PDF if export is available, and `REPORT_CHANGELOG_CURRENT.md` listing revisions, sources, recorded checks, missing artifacts and remaining verification. Leave the source report and application code intact.
5. Retain title page, declaration, certificate, acknowledgements, abstract, glossary, contents, lists of figures and tables, chapters 1–9, references and appendices in the source order. Reuse its actual Word styles, section breaks, headers, footers, Roman/Arabic page numbering, caption fields, reference style, paragraph spacing and page size. Use the original chapter titles and numbering wherever available. Refresh cross-references and the contents after final pagination.

## Establish the evidence before writing

Read [the handoff](CURRENT_PROJECT_CONTEXT.md), [run guide](README.md), [GUI walkthrough](docs/GUI.md), [database notes](docs/database.md), [remote goals](remote-hosts-explained.md), [design](MULTI_HOST_DESIGN.md) and [old changelog](REPORT_CHANGELOG.md). Compare each claim with source. Use the implementation for current behavior, dated test records for measured outcomes, and plans for future scope. Identify the revision with `git rev-parse HEAD` and `git status --short`. If work is uncommitted, label results as working-tree results.

Use these distinctions throughout the abstract, diagrams, testing, conclusions and slides:

| Claim | Evidence and permitted wording |
|---|---|
| Local monitoring | Docker SDK collection, diagnosis, comparison with previous working settings, SQLite storage, optional Ansible recovery, desktop/webhook notifications. Describe supported failure cases individually. |
| SSH monitoring | Repeated CLI host selections and GUI sessions connect through per-machine OpenSSH Unix socket forwarding. Each machine has a registration ID, event stream, retry state, history and periodic checks for failed starts. |
| Remote recovery | The GUI requests a Docker SDK start of an exited container over the selected SSH connection. Manual confirmation and automatic mode are distinct. Automatic mode is limited to one attempt per container ID per session. Remote restart uses the existing container. Local Ansible playbooks cover a broader set of actions. |
| Live demonstration | The user reported tests on a single Ubuntu laptop over loopback SSH, including a temporary port forward. Two registrations reached one Docker Engine. This establishes outage handling and reconnection on that setup. |
| Automated isolation | Simulated engines tested ticket and action routing and duplicate Engine rejection. Report these separately from live results. |
| Outstanding experiment | Two physically distinct laptops, or a VM with its own Engine, still need a live isolation run. Keep this marked pending until logs, Engine identities and before/after states establish it. |
| Future scope | VPN routing, bastion support, network-facing dashboard accounts, HTTPS/RBAC, remote builds and advanced remote playbooks require separate evidence. The current browser connects locally to the controller. Laptop reboot, OS monitoring and Docker daemon repair are outside the verified container restart workflow. |

## Chapter-by-chapter revision map

Follow the actual headings in the supplied DOCX. The descriptions below specify what to put under them.

### Preliminary pages

Write the abstract last. Cover the problem of diagnosing failures across machines, the central controller, SSH transport, host-scoped evidence, manual and optional automated restart, the live results and the outstanding two-engine test. Define SSH, Docker Engine, SDK, API, SQLite, OOM, snapshot, host ID and recovery verification. Include VPN and RBAC only where discussed as future work.

### Chapter 1 — Introduction

Retain the motivation and local baseline. In Sections 1.3–1.5 describe an operator on laptop A selecting laptop B, recognizing an incident, deciding whether to intervene and checking the result. Use measurable objectives: register a host, distinguish machines with identical container names, monitor concurrently, handle outages independently, record diagnoses and verify restart outcomes. State the Linux and accessible Docker socket assumptions.

### Chapter 2 — Literature and technology review

Keep relevant existing sources and update Section 2.4. Explain Docker Engine events, the Python Docker SDK, OpenSSH forwarding, SQLite and Ansible's local role. Compare the project's diagnosis and recovery checks with Docker restart policies. Cite primary documentation for technology behavior and project files for implementation choices. Verify every bibliography entry and its access date. Preserve existing citation numbering where possible. Check the old references [25]–[28] before reusing them.

### Chapter 3 — Requirements and analysis

Update Sections 3.2–3.7. Separate controller requirements from destination requirements. Include Python and the Docker SDK, SSH key and verified host identity, socket permissions, network reachability, Docker Engine, optional local Ansible and the bundled frontend. Document token validation, loopback access, secret redaction, reconnection, per-machine history and controller downtime. Define acceptance criteria for monitor-only behavior, stale-target rejection and isolation. Use [pyproject.toml](pyproject.toml) and [frontend/package.json](frontend/package.json) for dependency ranges. Record tested versions separately.

### Chapter 4 — Architecture

Update Sections 4.1–4.2. Show the browser and controller together on A, the local JSON API, host registry, watcher sessions, SQLite and the SSH connection to Docker on B. Show an optional second worker for another machine. Describe local and remote recovery paths separately. Explain how host IDs partition data, Docker Engine IDs identify the destination and full container IDs distinguish instances. Mention that a controller outage interrupts centralized observation.

### Chapter 5 — Detailed design

Preserve 5.1 and 5.2.1–5.2.9 where present. If using the original local report, insert 5.2.8 and 5.2.9 in the existing design style for SSH monitoring and remote recovery. Cover event subscription, callback order, retry intervals, outage deduplication, snapshot transitions, API routing, recovery checks, stop behavior and action storage. Describe database upgrades and the legacy `local` identity. Inspect the migration statements for actual table names and uniqueness constraints. Explain why two SSH addresses can lead to the same Engine.

### Chapter 6 — Implementation

Update 6.1 and 6.2 through 6.2.10. Where the old report ends at 6.2.9, add 6.2.10 for the SSH dashboard and remote recovery. Keep accurate local listings. Replace design-only paragraphs with short excerpts from these paths, verifying names in the checkout:

| Responsibility | Files to inspect |
|---|---|
| Commands, registration, testing and machine selection | `sentinel/cli.py`, `sentinel/hosts.py` |
| Concurrent SSH streams, watcher sessions, reconnect and automatic limits | `sentinel/remote.py` |
| Docker events, logs, settings, snapshots and history | `sentinel/monitoring/collector.py`, `sentinel/monitoring/tracker.py`, `sentinel/storage/store.py` |
| Diagnosis and change comparison | `sentinel/diagnosis/rules.py`, `sentinel/diagnosis/changes.py`, `sentinel/diagnosis/redact.py` |
| Recovery | `sentinel/recovery/remote.py`, `sentinel/recovery/engine.py`, `sentinel/recovery/automation.py` |
| GUI API and destination checks | `sentinel/interface/api.py`, `sentinel/watcher.py` |
| Browser machine selection, container actions and reports | `frontend/src/App.jsx`, `frontend/src/machines.js`, `frontend/src/pages/Containers.jsx`, `Reports.jsx`, `Events.jsx` in the same pages directory |

Describe a manual restart from confirmation through Docker inspection, start, four-second observation, optional Docker health result and action history. Explain the failed case and the limits of this short verification window. Distinguish GUI-owned monitoring from the read-only SSH CLI. Check the current GUI labels when naming controls.

### Chapter 7 — Testing and results

Retain the old TC1–TC20 identifiers. Check the old report before restating individual outcomes. The changelog records 535 passes and 13 failures on the earlier Windows baseline. Label those numbers as historical. Do not combine runs or compare pass percentages as if both systems used identical suites.

The recorded project handoff reports 688 Python tests and two frontend tests passed on the recovery build. The frontend bundle was rebuilt. Treat these as recorded results until rerun. Counts are tests, not coverage percentages. Label the following proposed additions with the next available numbers if TC21 onward are occupied:

| ID | Check | Evidence category | Result to document |
|---|---|---|---|
| TC21 | Register and test ubuntu-laptop | User terminal | SSH, Python and Docker available |
| TC22 | Crash office-demo | User terminal | Ticket #1 under ubuntu-laptop, local history empty |
| TC23 | Watch with one unreachable endpoint | User terminal | Ticket #2 arrived while offline-demo retried |
| TC24 | Automatically removed container | User terminal | Ticket #3 explained unavailable logs and suggested omitting --rm |
| TC25 | Open and close temporary SSH forward | User terminal | Back online, ticket #4 under offline-demo, second outage detected |
| TC26 | Select online and offline machines | User GUI observation | Containers, offline status and separate histories displayed |
| TC27 | Restart disposable exited container | Live loopback SSH and Chrome | Manual restart verified and action visible |
| TC28 | Crash once, then stay running | Live SSH API with filtered demo events | Automatic restart succeeded |
| TC29 | Crash again after restart | Live SSH API with filtered demo events | Failure recorded, no further automatic attempt in session |
| TC30 | Reject mismatched target, stale state and monitor-only changes | Automated tests | Check assertions in tests/test_hosts.py |
| TC31 | Same-name containers and separate machine histories | Simulated Docker clients | Check tests/test_hosts.py and both demo modules |
| TC32 | Monitor and recover across independent Engines | Pending live | Attach actual two-machine evidence before recording a pass |

For a fresh run, use the development commands in README.md. Record the command, date, revision, OS, Python, Docker and Node versions, exit code and complete pass/failure/skip counts. Keep raw results separate from the narrative. Use a labelled table for pending cases. Show pending cases separately from measured passes and failures in any graph.

### Chapter 8 — Conclusion

Relate each objective to an observed result. Explain the practical workflow from laptop A's local GUI through SSH to Docker. State which observations used loopback, which used simulations and which await an independent target. A short successful restart check establishes the observed Docker state during that interval, not long-term application correctness.

### Chapter 9 — Future work

Prioritize the independent-machine trial, then longer application health checks, broader remote playbooks, deployment hardening and optional routed networks. Treat multi-user browser access as a separate deployment project. Remove items already delivered from the old future-work list.

### References and appendices

Preserve the original reference style and appendix titles. Update Appendices A–D with current commands, configuration examples, package layout and relevant code listings according to the template. In Appendix E distinguish installed software, optional tools and external network services. Use README.md for installation, docs/GUI.md for controls and docs/database.md for storage. Sanitize usernames, private paths, tokens, webhook URLs, environment values and identifying addresses in submitted evidence.

## Figures and screenshots

Preserve the original numbering and captions wherever the subject still matches. Reconcile with the supplied list of figures before inserting any new items.

| Figure | Content to show |
|---|---|
| 4.1 | Controller, local GUI/API, SQLite, SSH forwards and Docker Engines |
| 4.2 | Operator, controller, managed machines and optional notification services |
| 5.1 | Actual classes, modules and relationships. Show functions as functions |
| 5.2 | Register, test, select, monitor, inspect reports, confirm restart, stop monitoring |
| 5.3 | Container crash → evidence → diagnosis → host-specific ticket → optional restart → verification → action |
| 5.4 | Mode selection, reconnect branch, eligibility and one-attempt limit |
| 5.5 | Data flow, trust boundaries and private SSH key remaining on the controller |
| 5.6 | Snapshot lifecycle, including the last good run for the same machine |
| 5.7 | Actual SQLite tables, host IDs, keys and deduplication rules |
| 6.5 | Verify the previous source-fix screenshot is embedded and renders correctly |

Create diagrams from the current code. Use the original report's figure style. Use actual browser screenshots for machine selection, online containers, offline mode, ticket details, restart confirmation, action history and automatic restart failure. Ask for missing captures or insert clearly marked draft placeholders. Keep original screenshots only where they match the described version. Label a loopback demo explicitly. Do not manufacture screenshots, environment details, elapsed times, identities, experimental results or references.

## Final independent-machine evidence

Use the README steps to register two different Engines. Save sanitized output from `python -m demos.two_engines ubuntu-laptop lab` and `python -m demos.recovery ubuntu-laptop lab`. Capture the same-name containers on both machines, the terminal outcomes, machine-filtered reports and the unaffected control machine. Perform a separate live disconnect/reconnect check. Record each outcome separately. Only change TC32 after reviewing the evidence.

## Final Word review

Refresh contents, cross-references, page numbers, figure and table lists. Render every page and inspect the cover, section breaks, captions, diagrams, source listings, test graphs and appendices for clipping or broken images. Check every stated result against a source. Deliver a short list of missing evidence along with the files. If the source DOCX is absent, explicitly identify which formatting details still require the original.
