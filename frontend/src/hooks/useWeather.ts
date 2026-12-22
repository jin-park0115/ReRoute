import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, readWeather, recommendWeather, watchWeather, type WeatherAnswer, type WeatherAsk } from '../services/api'
import type { WeatherPanelStatus } from '../types/records'

interface State { data?: WeatherPanelStatus; linked?: boolean; saving?: boolean; error?: string }
type Watch = WeatherPanelStatus['watches'][number]

/** 홈과 대화가 같은 서버 감지 상태를 구독한다. 페이지를 이동해도 조회는 한 번만 한다. */
export function useWeather() {
  const [state, setState] = useState<State>({})
  const version = useRef(0)
  const attempted = useRef(new Set<string>()) // 자동 요청은 같은 추천에 한 번만
  const [asking, setAsking] = useState<{ trip: string; id: string; action: WeatherAsk }>()
  const [notes, setNotes] = useState<Record<string, string>>({}) // 끝난 요청의 오류 문구. 성공은 빈 문자열
  const waiting = asking?.trip === state.data?.trip_key ? asking : undefined
  const syncWeather = useCallback((data?: WeatherPanelStatus, linked = false) => {
    version.current++
    setState({ data, linked })
  }, [])

  useEffect(() => {
    const { data, saving, error } = state
    if (!data?.watches.length || saving || waiting) return
    const ticket = version.current
    const delay = !error && data.watches.some(w => w.status === 'checking' || w.recommend?.status === 'pending') ? 2500 : 30000
    const timer = window.setTimeout(async () => {
      try {
        const latest = await readWeather()
        if (version.current !== ticket) return
        syncWeather(latest.trip_key === data.trip_key ? latest : undefined, state.linked)
      } catch {
        if (version.current !== ticket) return
        // 상태를 확인할 수 없을 때는 이전 제안을 계속 보여 주지 않는다.
        const watches = data.watches.map(w => ({ ...w, status: 'error' as const, peak_pct: null, advice: null }))
        setState({ ...state, data: { ...data, watches }, error: '최근 감지 상태를 확인하지 못했어요.' })
      }
    }, delay)
    return () => window.clearTimeout(timer)
  }, [state, waiting, syncWeather])

  async function change(action: WeatherAnswer, itemId: string, area = '') {
    const { data } = state
    if (!data || state.saving) return false
    const ticket = ++version.current
    setState({ data, linked: state.linked, saving: true })
    try {
      const latest = await watchWeather(action, itemId, area, data.trip_key)
      if (version.current !== ticket) return false
      syncWeather(latest.trip_key === data.trip_key ? latest : undefined, state.linked)
      return latest.trip_key === data.trip_key
    } catch (e) {
      if (version.current === ticket) setState({ data, linked: state.linked, error: e instanceof Error ? e.message : '답을 저장하지 못했어요.' })
      return false
    }
  }

  const idOf = (w: Watch) => [state.data?.trip_key, w.item_id, w.recommend?.key].join('|')

  async function recommend(w: Watch, action: WeatherAsk, feedback?: string) {
    const trip = state.data?.trip_key
    if (!trip || !w.recommend || waiting) return
    const id = idOf(w)
    // 응답을 기다리는 사이 여행이 바뀌었으면 버린다
    const apply = (latest: WeatherPanelStatus) => setState(s => s.data?.trip_key !== trip ? s
      : { ...s, data: latest.trip_key === trip ? latest : undefined, error: undefined })
    version.current++ // 먼저 떠난 조회가 새 결과를 덮지 않게 한다
    attempted.current.add(id)
    setAsking({ trip, id, action })
    let note = ''
    try {
      apply(await recommendWeather({ trip_key: trip, item_id: w.item_id, key: w.recommend.key, action, feedback,
        card_id: w.recommend.card?.card_id }))
    } catch (e) {
      note = e instanceof ApiError ? e.message : '추천을 받지 못했어요.'
      if (e instanceof ApiError && e.status === 412) await readWeather().then(apply, () => undefined)
    }
    setNotes(n => ({ ...n, [id]: note }))
    setAsking(a => a?.id === id ? undefined : a)
  }

  // 묻지 않아도 추천을 한 번 요청한다. 실패하면 화면의 [다시 확인하기]로만 다시 보낸다.
  useEffect(() => {
    if (state.saving || waiting) return
    const next = state.data?.watches.find(w => w.status === 'ok' && w.advice
      && w.recommend?.status === 'needed' && !attempted.current.has(idOf(w)))
    if (next) void recommend(next, 'initial')
  }, [state, waiting])

  const recommendState = (w: Watch) => ({
    asking: waiting?.id === idOf(w) ? waiting.action : undefined, disabled: !!waiting || !!state.saving, note: notes[idOf(w)],
  })

  return { ...state, syncWeather, change, recommend, recommendState }
}

export type Weather = ReturnType<typeof useWeather>
