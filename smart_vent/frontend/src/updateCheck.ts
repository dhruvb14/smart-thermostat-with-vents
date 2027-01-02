// SPDX-License-Identifier: AGPL-3.0-or-later
import type { UpdateCheck } from "./api";

/** "Plenum" or "Plenum (Beta)", matching the add-on's name in Home Assistant (#828). */
export function productName(check: UpdateCheck): string {
  return check.channel === "beta" ? "Plenum (Beta)" : "Plenum";
}
