// 설정 화면(#109)의 입력 조각: 묶음 제목, 여러 개 중 하나 고르기, 켜고 끄기
import type { ReactNode } from 'react'

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <fieldset className="border-b border-line py-3.5 last:border-0">
      <legend className="float-left mb-2 w-full text-[15px] font-bold">{label}</legend>
      {hint && <p className="sub clear-both -mt-1 mb-2">{hint}</p>}
      <div className="clear-both">{children}</div>
    </fieldset>
  )
}

export interface ChoiceItem<T> { value: T; label: string; disabled?: boolean; note?: string }

/** 여러 개 중 하나. 준비 중인 선택지는 보이되 고를 수 없다 */
export function Choice<T>({ name, items, value, onChange }: {
  name: string; items: ChoiceItem<T>[]; value: T; onChange: (v: T) => void
}) {
  return (
    <div role="radiogroup" aria-label={name} className="flex flex-wrap gap-2">
      {items.map((it) => {
        const on = it.value === value
        return (
          <button key={String(it.value)} type="button" role="radio" aria-checked={on} disabled={it.disabled}
            onClick={() => onChange(it.value)}
            className={`min-h-11 rounded-2xl px-3.5 text-sm transition-colors duration-200 disabled:opacity-50 ${
              on ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-choice text-ink font-semibold'}`}>
            {it.label}{it.note && <small className="ml-1 text-xs font-normal">{it.note}</small>}
          </button>
        )
      })}
    </div>
  )
}

export function Toggle({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex min-h-11 cursor-pointer items-center justify-between gap-3 text-[15px] font-bold">
      {label}
      <input type="checkbox" role="switch" checked={checked} onChange={(e) => onChange(e.target.checked)}
        className="peer sr-only" />
      <span aria-hidden className="relative h-7 w-12 shrink-0 rounded-full bg-field transition-colors duration-200 peer-checked:bg-primary peer-focus-visible:outline-2 peer-focus-visible:outline-primary after:absolute after:top-1 after:left-1 after:size-5 after:rounded-full after:bg-white after:transition-transform after:duration-200 peer-checked:after:translate-x-5" />
    </label>
  )
}
