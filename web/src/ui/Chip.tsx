import type { HTMLAttributes } from "react";

import styles from "./Chip.module.css";

export type ChipTone = "neutral" | "accent" | "warning" | "danger" | "success";

export interface ChipProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: ChipTone;
}

/** A short status or category label. Colour is never the only signal: the text says it. */
export function Chip({ tone = "neutral", className, ...rest }: ChipProps) {
  return <span className={[styles.chip, styles[tone], className].filter(Boolean).join(" ")} {...rest} />;
}
