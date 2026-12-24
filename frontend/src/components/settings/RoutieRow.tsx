import { useRef, useState } from 'react'
import { ChevronRight } from 'lucide-react'
import { myRoutie, Routie, RoutiePicker, ROUTIE_NAMES } from '../chat/Routie'

/** 설정의 루티 바꾸기. 여행 설정과 달리 이 기기에 바로 저장한다 */
export function RoutieRow() {
  const [sheet, setSheet] = useState(myRoutie)
  const picker = useRef<HTMLDialogElement>(null)
  return <>
    <button type="button" aria-haspopup="dialog" className="mb-4 flex min-h-14 w-full items-center justify-between gap-2 font-normal"
      onClick={() => picker.current?.showModal()}>
      루티 바꾸기
      <span className="flex items-center gap-1">
        <span className="sr-only">지금은 {ROUTIE_NAMES[sheet]}</span>
        <Routie sheet={sheet} size={44} still />
        <ChevronRight size={18} aria-hidden />
      </span>
    </button>
    <RoutiePicker ref={picker} sheet={sheet} onPick={setSheet} />
  </>
}
