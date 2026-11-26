import type { ChipTone } from "../../ui";

export const KIND_LABELS: Record<string, string> = {
  section: "Section version",
  rule: "Final rule",
  interim_final_rule: "Interim final rule",
  proposed_rule: "Proposed rule",
  order: "Order",
  correction: "Correction",
  notice: "Notice",
};

export const SOURCE_LABELS: Record<string, string> = {
  ecfr_section_version: "eCFR sections",
  fr_document: "Federal Register",
};

/** Proposed rules are never in force: they are flagged wherever they appear. */
export function kindTone(kind: string): ChipTone {
  if (kind === "proposed_rule") return "warning";
  if (kind === "section") return "neutral";
  return "accent";
}

export function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

/** Labels for clause kinds that are not ordinary paragraphs or text. */
export const CLAUSE_KIND_LABELS: Record<string, string> = {
  note: "Note",
  example: "Example",
  extract: "Extract",
  footnote: "Footnote",
  table: "Table",
  image: "Image",
  citation: "Source",
  amendment_link: "Amendment link",
  approval: "OMB approval",
  elision: "Omitted text",
  heading: "Heading",
  trailer: "Trailer",
  preamble: "Preamble",
  preamble_part: "Preamble",
  front_matter: "Masthead",
  supplementary: "Supplementary information",
  list_of_subjects: "List of subjects",
  regtext: "Regulatory text",
  chapter: "Chapter",
  part: "Part",
  subpart: "Subpart",
  amendatory_instruction: "Amendatory instruction",
  authority: "Authority",
  appendix: "Appendix",
  signature: "Signature",
  contents: "Contents",
  other: "Unclassified",
};
