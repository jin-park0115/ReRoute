// 예제 기록 하나를 못 읽어도 나머지 장면과 일반 여행은 열린다(#271). 정적 기록 파일로 fetch를 흉내 낸다.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { firstRun, loadAll, loadRun } from './records'

const DIR = fileURLToPath(new URL('../../public/records', import.meta.url))
const S33 = JSON.parse(readFileSync(join(DIR, 'S33.state.json'), 'utf-8'))
/** 실제 S33 기록에서 한 곳만 망가뜨린다 */
const broken = (f: (r: typeof S33) => void) => { const r = structuredClone(S33); f(r); return JSON.stringify(r) }

function serve(down: string[], replace: Record<string, string> = {}) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const name = url.split('/records/')[1]
    if (down.includes(name)) return new Response('', { status: 503 })
    return new Response(replace[name] ?? readFileSync(join(DIR, name), 'utf-8'))
  }))
}

afterEach(() => vi.unstubAllGlobals())

describe('예제 기록 일부 실패', () => {
  it('S33만 못 읽으면 S33만 사유와 함께 빠지고 일반 여행·S1은 열린다', async () => {
    serve(['S33.jsonl'])
    const { index, runs, failed } = await loadAll()
    expect(failed).toEqual({ S33: 'S33.jsonl: 503' })
    expect(Object.keys(runs)).toHaveLength(index.scenarios.length - 1)
    expect(firstRun(index, runs, false)).toBe('S1') // ?view=routie
    expect(firstRun(index, runs, true)).toBe('S1') // ?demo=1
    serve([]) // 다시 시도: 그 장면만 다시 읽는다
    expect((await loadRun(index.scenarios.find((s) => s.id === 'S33')!)).entry.id).toBe('S33')
  })

  it('일반 여행의 기록(S1)을 못 읽으면 다른 예제로 바꾸지 않는다. 시연은 읽은 장면부터', async () => {
    serve(['S1.state.json'])
    const { index, runs, failed } = await loadAll()
    expect(Object.keys(failed)).toEqual(['S1'])
    expect(firstRun(index, runs, false)).toBeUndefined() // 오류 화면과 다시 시도
    expect(firstRun(index, runs, true)).toBe('S2')
  })

  it.each([
    ['S33.state.json', '{}'], // 200인 빈 객체(리뷰 P2)
    ['S33.state.json', '{"initial": {"items": [], "proposals": []}, "steps": [{}]}'], // 단계 안이 비었음
    ['S33.jsonl', '{"no_event_id": 1}\n'],
    // 배열 안 원소(재리뷰 P2): 화면이 i.type·p.proposal_id·a.id를 바로 읽는다
    ['S33.state.json', broken((r) => { r.initial.items = [null] })],
    ['S33.state.json', broken((r) => { r.steps[0].proposals = [{ proposal_id: 'P' }] })],
    ['S33.state.json', broken((r) => { r.steps[0].shown.alternatives = [null] })],
  ])('200이어도 필수 구조가 없는 장면(%s=%s)은 형식 오류로 빠지고 나머지는 열린다', async (name, body) => {
    serve([], { [name]: body })
    const { index, runs, failed } = await loadAll()
    expect(failed).toEqual({ S33: 'S33: 기록 형식 오류' })
    expect(firstRun(index, runs, false)).toBe('S1')
    serve([]) // 고쳐진 뒤 다시 시도
    expect((await loadRun(index.scenarios.find((s) => s.id === 'S33')!)).record.steps.length).toBeGreaterThan(0)
  })

  it('목록(index.json)을 못 읽으면 전체 실패', async () => {
    serve(['index.json'])
    await expect(loadAll()).rejects.toThrow('index.json: 503')
  })
})
