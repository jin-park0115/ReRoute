import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { VendorReplies } from './VendorReplies'

it('업체 회신은 항공편 공지와 별개로 보여 주며 예약 변경 동작은 제공하지 않는다', () => {
  expect(renderToStaticMarkup(<VendorReplies />)).toBe('')
  const html = renderToStaticMarkup(<VendorReplies replies={[
    { item_id: 'r', name: '한라렌터카', received: '01/15 17:25', messages: ['01/16 09:00 픽업 가능 · 업체 확정 필요'] },
    { item_id: 'h', name: '숙소', received: '01/15 17:35', messages: ['체크인 마감 01/15 22:00 · 80분 남음'] },
  ]} />)
  expect(html).toContain('01/16 09:00')
  expect(html).toContain('최근 회신 01/15 17:25')
  expect(html).toContain('80분 남음')
  expect(html).toContain('실제 예약은 그대로')
  expect(html).not.toContain('<button')
})
