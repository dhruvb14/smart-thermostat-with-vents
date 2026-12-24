// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useRef, useState } from "react";
import { getHAEntities, type HAEntity } from "../api";

interface Props {
  domain: string | string[];
  placeholder?: string;
  hasAttribute?: string;
  excludeIcon?: string;
  /** Only entities with this device_class attribute, e.g. "humidity". */
  deviceClass?: string;
  /**
   * Only entities that may be a room temperature sensor (#782): no
   * device_class other than temperature and no unit other than °F/°C.
   */
  temperatureSensor?: boolean;
  /** For a label's htmlFor. */
  id?: string;
  disabled?: boolean;
  onSelect: (entityId: string) => void;
}

export default function EntityPicker({
  domain,
  placeholder,
  hasAttribute,
  excludeIcon,
  deviceClass,
  temperatureSensor,
  id,
  disabled,
  onSelect,
}: Props) {
  const [query, setQuery] = useState("");
  const [entities, setEntities] = useState<HAEntity[]>([]);
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  // Keyed on the domains' content: a caller passing an array literal hands
  // over a new array on every render, which would refetch on every keystroke
  // in the surrounding form.
  const domains = Array.isArray(domain) ? domain.join(",") : domain;

  useEffect(() => {
    getHAEntities(domains, { hasAttribute, excludeIcon, deviceClass, temperatureSensor })
      .then(setEntities)
      .catch(() => {});
  }, [domains, hasAttribute, excludeIcon, deviceClass, temperatureSensor]);

  const filtered = entities
    .filter(
      (e) =>
        e.entity_id.toLowerCase().includes(query.toLowerCase()) ||
        e.friendly_name.toLowerCase().includes(query.toLowerCase())
    )
    .slice(0, 30);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, []);

  return (
    <div className="entity-picker" ref={ref}>
      <input
        id={id}
        disabled={disabled}
        className="form-control"
        placeholder={
          placeholder ?? `Search ${Array.isArray(domain) ? domain.join(" / ") : domain} entities…`
        }
        value={query}
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
      />
      {open && filtered.length > 0 && (
        <div className="entity-dropdown">
          {filtered.map((e) => (
            <div
              key={e.entity_id}
              className="entity-option"
              onMouseDown={() => {
                onSelect(e.entity_id);
                setQuery("");
                setOpen(false);
              }}
            >
              <div>{e.friendly_name}</div>
              <div className="entity-id">{e.entity_id}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
