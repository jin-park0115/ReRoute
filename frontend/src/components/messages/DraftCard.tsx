import { Copy } from 'lucide-react'
import { useRef, useState } from 'react'
import { DRAFT_LABEL, VENDOR } from '../common/labels'
import { Badge, Evidence } from '../common/ui'
import { hhmm, type TripView } from '../../services/tripView'
import type { Draft } from '../../types/records'

interface Props {
  draft: Draft
  value: string
  onChange: (text: string) => void
  toast: (t: string) => void
  v: TripView
}

/** 업체 요청 초안 아래에 붙는 회신 상태: 승인 전 → 대기 → 확인·거절·시간 초과 */
function VendorStatusRow({ v }: { v: TripView }) {
  const vendor = v.vendor
  if (!vendor) return null
  const label = VENDOR[vendor.status]
  const deadline = vendor.deadline && hhmm(vendor.deadline, v.tz)
  return (
    <div className="mt-3 rounded-xl bg-white p-4">
      <div className="flex items-center justify-between gap-2">
        <b className="text-sm">업체 회신</b>
        <Badge tone={label.tone}>{label.text}</Badge>
      </div>
      {vendor.reply ? (
        <p className="mt-1.5 text-sm">“{vendor.reply.quote}” <small className="text-sub">· {hhmm(vendor.reply.at, v.tz)}</small></p>
      ) : (
        <p className="sub">
          {vendor.status === 'waiting' && `${deadline ? `${deadline}까지 ` : ''}회신이 없으면 다시 알려 드려요.`}
          {vendor.status === 'timeout' && `${deadline ? `${deadline}까지 ` : ''}회신이 없었어요. 다른 방법을 정해 주세요.`}
        </p>
      )}
    </div>
  )
}

export function DraftCard({ draft, value, onChange, toast, v }: Props) {
  const label = DRAFT_LABEL[draft.kind]
  const area = useRef<HTMLTextAreaElement>(null)
  const long = value.split('\n').length > 4 || value.length > 160 // 모바일 한 화면에 여러 초안이 보이게 긴 것만 접는다
  const [open, setOpen] = useState(!long)
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      toast('문구를 복사했어요')
    } catch {
      setOpen(true) // 접혀 있으면 펼쳐서 직접 고를 수 있게
      area.current?.focus()
      area.current?.select()
      toast('선택된 문구를 직접 복사해 주세요')
    }
  }
  return (
    <div className="box">
      <div className="flex items-center justify-between gap-2.5">
        <h2 className="m-0 text-base">{label}</h2>
        <button type="button" className="btn flex-none" onClick={copy}>
          <Copy size={16} aria-hidden />복사<span className="sr-only"> · {label}</span>
        </button>
      </div>
      {open ? (
        <textarea ref={area} aria-label={`${label} 문구`} value={value} onChange={(e) => onChange(e.target.value)}
          rows={Math.min(10, Math.max(4, Math.ceil(value.length / 20) + 1))} // 모바일 폭 한 줄 약 20자
          className="mt-3 w-full resize-y rounded-2xl border border-input bg-white p-4 leading-[1.7]" />
      ) : (
        <div className="mt-3 rounded-xl bg-white p-4"><p className="line-clamp-3 whitespace-pre-line text-sm leading-[1.7]">{value}</p></div>
      )}
      {long && (
        <button type="button" className="link mt-1" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? '접기' : '전체 보기·고치기'}
        </button>
      )}
      {draft.needs_vendor_confirmation && <p className="sub">업체가 아직 확인하지 않아 확정된 것처럼 쓰지 않았어요.</p>}
      {draft.kind === 'vendor_request' && <VendorStatusRow v={v} />}
      <Evidence summary="이 내용을 쓴 이유" quotes={draft.citations} sources={v.sources} />
    </div>
  )
}
