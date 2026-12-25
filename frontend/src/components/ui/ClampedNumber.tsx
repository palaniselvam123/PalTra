"use client";

import { useEffect, useState, type InputHTMLAttributes } from "react";

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "type" | "min" | "max"> & {
  value: number;
  min: number;
  max: number;
  onValue: (v: number) => void;
};

/**
 * A number box that lets the person type freely and keeps the value inside min..max.
 * Clamping on every key press made a box with min 50 jump to 50 on the first digit ("7" → 50),
 * so on a phone only the two ends could be entered. Here a typed value inside the range is sent
 * at once; anything else is held as typed and brought into the range when the box is left.
 */
export function ClampedNumber({ value, min, max, onValue, onBlur, inputMode, ...rest }: Props) {
  const [text, setText] = useState(String(value));
  const [editing, setEditing] = useState(false);
  useEffect(() => {
    if (!editing) setText(String(value));
  }, [value, editing]);
  const clamp = (n: number) => Math.min(max, Math.max(min, n));
  return (
    <input
      {...rest}
      type="number"
      inputMode={inputMode ?? (Number.isInteger(Number(rest.step ?? 1)) && Number.isInteger(min) ? "numeric" : "decimal")}
      min={min}
      max={max}
      value={editing ? text : String(value)}
      onFocus={() => {
        setEditing(true);
        setText(String(value));
      }}
      onChange={(e) => {
        const t = e.target.value;
        setText(t);
        const n = Number(t);
        if (t.trim() !== "" && Number.isFinite(n) && n >= min && n <= max) onValue(n);
      }}
      onBlur={(e) => {
        const n = Number(text);
        const v = text.trim() === "" || !Number.isFinite(n) ? value : clamp(n);
        if (v !== value) onValue(v);
        setText(String(v));
        setEditing(false);
        onBlur?.(e);
      }}
    />
  );
}
