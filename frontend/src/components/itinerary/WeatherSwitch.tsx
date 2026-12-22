import type { Weather } from '../../hooks/useWeather'
import { WeatherArea } from '../common/WeatherArea'

const STATUS = {
  checking: '예보를 확인하고 있어요.',
  waiting: '시작 7일 전부터 확인해요.',
  missing: '예보가 일부 비어 있어 다시 확인할게요.',
  error: '예보를 가져오지 못했어요. 잠시 뒤 다시 확인할게요.',
}

/** 내 일정에서 일정 하나의 날씨 감지를 직접 켜고 끈다. 이름만으로 야외인지 알 수 없는 일정도 켤 수 있다 */
export function WeatherSwitch({ id, name, weather, onClose, onDone }: {
  id: string; name: string; weather: Weather; onClose: () => void; onDone: (message: string) => void
}) {
  const { data, error } = weather
  const watch = data?.watches.find((w) => w.item_id === id)
  const busy = !!weather.saving
  const change = async (action: 'start' | 'stop', area: string, message: string) => {
    if (await weather.change(action, id, area)) onDone(message)
  }
  return (
    <div role="group" aria-label={`${name} 날씨 확인`} className="ml-[60px] rounded-2xl bg-white p-4 text-sm shadow-[0_2px_10px_rgb(21_44_54/0.07)]">
      <div className="flex items-center justify-between gap-2">
        <b className="min-w-0 break-keep">이 일정 날씨 확인</b>
        <button type="button" onClick={onClose} className="link min-h-11 shrink-0">닫기</button>
      </div>
      <p className="truncate">{name}</p>
      {watch ? <div className="flex items-center justify-between gap-2">
        <p className="sub">{watch.area} · {watch.status === 'ok' ? `강수 확률 최대 ${watch.peak_pct}%` : STATUS[watch.status]}</p>
        <button type="button" disabled={busy} className="link min-h-11 shrink-0"
          onClick={() => void change('stop', '', `${name} 날씨 확인을 껐어요.`)}>감지 중지</button>
      </div> : <>
        <p className="sub">비나 강풍 예보가 있으면 알려 드려요.</p>
        <WeatherArea name={name} area={data?.off?.find((o) => o.item_id === id)?.area ?? null} areas={data?.areas ?? []} busy={busy}
          label="켜기" onStart={(area) => void change('start', area, `${name} 날씨를 살펴볼게요.`)} />
      </>}
      {error && <p role="alert" className="mt-2 text-warn">{error}</p>}
    </div>
  )
}
