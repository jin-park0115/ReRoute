/** 예보 지역을 골라 그 일정의 날씨 감지를 켠다. 서버가 아는 지역은 미리 골라 둔다 */
export function WeatherArea({ name, area, areas, busy, label, onStart }: {
  name: string; area: string | null; areas: string[]; busy: boolean; label: string; onStart: (area: string) => void
}) {
  return (
    <form className="mt-2 flex gap-2" onSubmit={(e) => {
      e.preventDefault()
      onStart((e.currentTarget.elements.namedItem('area') as HTMLSelectElement).value)
    }}>
      <select name="area" required defaultValue={area ?? ''} aria-label={`${name} 지역`} className="min-h-11 min-w-0 flex-1 rounded-xl border border-field px-2">
        <option value="" disabled>지역 선택</option>
        {areas.map((a) => <option key={a} value={a}>{a}</option>)}
      </select>
      <button type="submit" className="link min-h-11 shrink-0" disabled={busy}>{label}</button>
    </form>
  )
}
