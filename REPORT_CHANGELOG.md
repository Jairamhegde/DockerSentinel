# Report Changelog

## Deliverable and scope

`MCA461P_Minor_Project_Report_DockerSentinel_Updated.docx` is a separate copy of the original report. It incorporates the proposed centralized multi-host design while distinguishing it from the existing single-host implementation. No DockerSentinel application source was changed. No Docker, Ubuntu, dependency installation, or feature testing was performed for this report update.

## Sections revised

- Abstract and glossary: added the multi-host purpose, evidence boundary, host identity, SSH, VPN, and role terminology.
- Chapters 1–3: revised problem, objectives, scope, methodology, literature/technology discussion, operating assumptions, functional requirements, external interfaces, security, reliability, portability, and constraints.
- Chapters 4–5: revised architecture, context, interactions, host-specific snapshot/recovery/database design; added Sections 5.2.8 and 5.2.9.
- Chapter 6: retained existing source listings and single-host implementation descriptions as the implementation baseline; added Section 6.2.10 explaining the integration design.
- Chapters 8–9: revised the conclusion to separate measured single-host results from the multi-host design and adjusted future work.
- References and Appendix E: added official Docker, Ansible, OWASP, and WireGuard documentation as references [25]–[28] and named the extension’s external dependencies.
- Contents and figure list: added three subsection entries, updated the affected figure labels, and refreshed Word page-reference fields. Existing table names remained applicable.

## Diagrams

Replaced the design figures 4.1, 4.2, 5.1–5.5, and 5.7 with multi-host architecture, context, class, use case, sequence, activity, data-flow, and host-specific database views. Figure 5.6 (snapshot lifecycle), all application screenshots, and the Chapter 7 test graph were retained. The original Figure 6.5 drawing pointed to a missing image relationship; its original `gui_fixes.png` image was reinserted at the same caption position without creating a new screenshot.

## Design decisions and assumptions

The extension keeps a single central controller and local SQLite store for a modest number of Linux Docker hosts. Each registered host has an immutable ID, a separate runtime, Docker connection, retry state, and recovery policy. SSH access must be verified against the selected Docker SDK transport and event stream. Ansible actions must target one host through explicit inventory and be verified after execution. Network dashboard access depends on HTTPS and server-side role enforcement. VPN software provides private routing where needed and is managed outside DockerSentinel. Windows controller and remote Windows host support remain unverified.

## Existing evidence preserved

Chapter 7’s paragraph text, tables, recorded results, and graph remain unchanged. Its test cases TC1–TC20 and the recorded 535-pass/13-fail Windows suite result concern the earlier single-host build. They do not validate multi-host monitoring, remote Ansible, HTTPS, accounts, or VPN operation. The original application screenshot image content was retained; Figure 6.5 was restored from image bytes already present in the source DOCX.

## Revisit after implementation

1. Abstract, Sections 1.3–1.5, 2.4, and 3.2–3.7: align objectives, requirements, prerequisites, supported platforms, and actual defaults with the finished feature.
2. Sections 4.1–4.2 and 5.1–5.2.9: adjust diagrams, module names, SSH transport, schema keys, role model, and policy flow to match the implemented code.
3. Sections 6.1–6.2.10 and Appendices A–D: add actual host-management code excerpts, commands, deployment steps, configuration keys, repository layout, and source-backed counts; retain or correct existing snippets as needed.
4. Chapter 7 and its tables/graph: add new multi-host test cases and measured results only after actual Linux/Docker/SSH/VPN runs. Update UI screenshots after the dashboard exists; existing screenshots currently show single-host functionality.
5. Chapters 8–9: replace design-only conclusions with evidence-supported findings and remaining limitations.
6. Contents, figure/table lists, and page references: refresh once screenshots and test material are finalized and the professor’s required page count is known.

## Formatting and review notes

The original RVCE cover, certificate, declaration, names, logo, margins, styles, headers/footers, and section breaks were retained through edits to a copy of the DOCX. Word repaginated the updated report to 70 pages versus 51 pages recorded in the original DOCX metadata; the report is longer because the original detailed implementation and Chapter 7 evidence were kept while the multi-host design was integrated. A final visual pagination check in Word is recommended before submission, especially around the new diagrams, new Heading 3 subsections, and reference list. No new multi-host application screenshot or test result was fabricated.
