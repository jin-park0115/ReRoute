import { useCallback, useEffect, useRef, useState } from 'react'
import { readWeather, watchWeather } from '../services/api'
import type { WeatherPanelStatus } from '../types/records'

interface State { data?: WeatherPanelStatus; linked?: boolean; saving?: boolean; error?: string }

/** 홈과 대화가 같은 서버 감지 상태를 구독한다. 페이지를 이동해도 조회는 한 번만 한다. */
export function useWeather() {
  const [state, setState] = useState<State>({})
  const version = useRef(0)
  const syncWeather = useCallback((data?: WeatherPanelStatus, linked = false) => {
    version.current++
    setState({ data, linked })
  }, [])

  useEffect(() => {
    const { data, saving, error } = state
    if (!data?.watches.length || saving) return
    const ticket = version.current
    const delay = !error && data.watches.some(w => w.status === 'checking') ? 2500 : 30000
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
  }, [state, syncWeather])

  async function change(action: 'start' | 'stop', itemId: string, area: string) {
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
      if (version.current === ticket) setState({ data, linked: state.linked, error: e instanceof Error ? e.message : '감지 설정을 저장하지 못했어요.' })
      return false
    }
  }

  return { ...state, syncWeather, change }
}
