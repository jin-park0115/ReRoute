import { renderToStaticMarkup } from 'react-dom/server'
import { MapPin } from 'lucide-react'
import { expect, it } from 'vitest'
import { Timeline } from './Timeline'

it('이동 정보가 있는 구간만 표시하고 차량 시간만으로도 부족한 경우를 강조한다', () => {
  const rows = ['10:00', '11:00', '11:30'].map(time => ({
    key: time, at: '2027-01-15T' + time + ':00Z', time, title: '약속', category: '약속', icon: MapPin,
  }))
  const days = [{ key: 'day', label: '', date: '', rows }]
  const html = renderToStaticMarkup(<Timeline single days={days} nextKey="11:00"
    legs={new Map([['11:00', { minutes: 40, meters: 31000 }]])} />)
  expect(html).toContain('차로 약 40분 · 31km · 10분 부족해요')
  expect(html).not.toContain('1시간')
  expect(html.match(/aria-current="step"/g)).toHaveLength(1)
  expect(html.match(/border-dashed/g)).toHaveLength(2)
})
