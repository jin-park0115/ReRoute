import { useEffect, useState } from 'react'
import { locateItems, type MapChoice, type MapLocationsResult } from '../../services/api'
import type { Item } from '../../types/records'
import { Meter, Spinner } from '../common/ui'

type Lookup = {
  key: string
  results: MapLocationsResult
  picked: Record<string, MapChoice>
  busy?: boolean
  error?: boolean
}

/** 검색 결과는 현재 화면에서만 사용하고 여행·날짜·장소가 달라지면 폐기한다. */
export function useMapLocations(tripId: string | undefined, day: string | undefined, missing: Item[]) {
  const [attempt, retry] = useState(0)
  const key = JSON.stringify([tripId, day, attempt, missing.map(i => [i.id, i.revision, i.name, i.location])])
  const idsKey = JSON.stringify(missing.map(i => i.id))
  const [state, setState] = useState<Lookup>()
  useEffect(() => {
    const ids: string[] = JSON.parse(idsKey)
    if (!tripId || !ids.length) { setState(undefined); return }
    let live = true
    const timer = window.setTimeout(async () => {
      const results: MapLocationsResult = {}
      const picked: Record<string, MapChoice> = {}
      try {
        for (let k = 0; k < ids.length; k += 3) {
          const batch = await locateItems(tripId, ids.slice(k, k + 3))
          if (!live) return
          Object.assign(results, batch)
          for (const [id, row] of Object.entries(batch)) {
            if (row.automatic && row.choices?.length === 1) picked[id] = row.choices[0]
          }
          setState({ key, results: { ...results }, picked: { ...picked }, busy: k + 3 < ids.length })
        }
      } catch {
        if (live) setState({ key, results, picked, error: true })
      }
    }, 150)
    return () => { live = false; window.clearTimeout(timer) }
  }, [key, idsKey, tripId])
  const current: Lookup = state?.key === key ? state : { key, results: {}, picked: {}, busy: true }
  function choose(id: string, choice: MapChoice) {
    setState(s => s?.key === key ? { ...s, picked: { ...s.picked, [id]: choice } } : s)
  }
  return { ...current, choose, retry: () => retry(n => n + 1) }
}

export function googleMapsUrl(query: string) {
  return 'https://www.google.com/maps/search/?' + new URLSearchParams({ api: '1', query })
}

export function MapLocations({ items, lookup }: { items: Item[]; lookup: ReturnType<typeof useMapLocations> }) {
  const { busy, error, results, picked, choose, retry } = lookup
  const pending = items.filter(i => !picked[i.id])
  const hasPlaces = pending.some(i => results[i.id]?.choices?.length)
  const hasMissing = pending.some(i => !results[i.id]?.choices?.length && !results[i.id]?.maps_query)
  const found = items.filter(i => results[i.id]).length
  const counted = busy && items.length > 3 // 세 곳씩 찾아서, 네 곳부터 중간 결과가 있다
  return <section className="mt-2 rounded-2xl bg-chip px-4 py-3 text-sm" aria-label="일정 위치 확인">
    <p role="status" className="text-sub">{busy ? <>{!counted && <><Spinner /> </>}장소 위치를 찾고 있어요{counted && <b className="float-right text-primary tabular-nums">{items.length}곳 중 {found}곳</b>}</>
      : error ? '일부 장소의 위치를 찾지 못했어요.'
      : hasPlaces ? '맞는 장소를 골라 주세요.'
      : hasMissing ? '위치를 찾지 못한 일정은 목록에만 보여 드려요.'
      : pending.length ? '해외 일정은 Google 지도에서 확인해 주세요.'
      : '찾은 위치를 지도에 표시했어요.'}</p>
    {counted && <Meter done={found} total={items.length} />}
    {!!Object.keys(picked).length || hasPlaces
      ? <p className="mt-1 text-xs text-sub">장소 검색 카카오</p> : null}
    {pending.map(i => {
      const result = results[i.id]
      if (result?.maps_query) return <a className="mt-2 block rounded-xl bg-white p-3 font-bold underline underline-offset-4"
        key={i.id} target="_blank" rel="noopener noreferrer" href={googleMapsUrl(result.maps_query)}>
        {i.name || i.location} · Google 지도에서 열기</a>
      return result?.choices?.length ? <div className="mt-2" key={i.id}>
        <b>{i.name || i.location}</b>
        {result.choices.map((choice, n) => <button type="button" key={n} disabled={busy}
          className="mt-1 block min-h-11 w-full rounded-xl bg-white px-3 py-2 text-left"
          onClick={() => choose(i.id, choice)}>{choice.label}</button>)}
      </div> : null
    })}
    {!busy && (hasMissing || error) && <button type="button" className="mt-1 min-h-11 font-semibold underline underline-offset-4"
      onClick={retry}>위치 다시 찾기</button>}
  </section>
}
