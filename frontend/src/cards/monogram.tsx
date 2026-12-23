import { Monogram as SharedMonogram } from "../design/monogram";
import type { MonogramProps } from "../design/monogram";

export {
  monogramColor,
  monogramFor,
  monogramInitials,
} from "../design/monogram";
export type { MonogramProps, MonogramSpec } from "../design/monogram";

/** Card-compatible default class around the single shared implementation. */
export function Monogram(props: MonogramProps) {
  return <SharedMonogram {...props} className={props.className ?? "rr-card-monogram"} />;
}
