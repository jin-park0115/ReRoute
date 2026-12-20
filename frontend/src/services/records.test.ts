// 예제 기록 하나를 못 읽어도 나머지 장면과 일반 여행은 열린다(#271). 정적 기록 파일로 fetch를 흉내 낸다.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { firstRun, loadAll, loadRun } from './records'

const DIR = fileURLToPath(new URL('../../public/records', import.meta.url))

function serve(down: string[]) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const name = url.split('/records/')[1]
    if (down.includes(name)) return new Response('', { status: 503 })
    return new Response(readFileSync(join(DIR, name), 'utf-8'))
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

  it('목록(index.json)을 못 읽으면 전체 실패', async () => {
    serve(['index.json'])
    await expect(loadAll()).rejects.toThrow('index.json: 503')
  })
})
