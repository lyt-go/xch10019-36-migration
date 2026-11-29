<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>行为观测时间迁移与日统计</h2>
        <p class="page-desc">
          把旧版单一起止时间文本迁移为带日期区间，跨午夜按半开区间在午夜拆分（00:00 边界不重复计入），
          为数据分析提供可复算的日统计依据；无法反推日期的存量文本仅可查看，不假定当天、不纳入分钟数。
        </p>
      </div>
    </header>

    <nav class="tab-bar">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        class="tab-btn"
        :class="{ active: activeTab === tab.key }"
        type="button"
        @click="switchTab(tab.key)"
      >
        {{ tab.label }}
      </button>
    </nav>

    <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
    <p v-if="infoMessage" class="info-text">{{ infoMessage }}</p>

    <!-- 1. 观测区间依据 -->
    <div v-if="activeTab === 'intervals'" class="panel">
      <div class="toolbar">
        <button class="btn primary" type="button" @click="loadIntervals">刷新区间依据</button>
        <label class="inline-filter">
          观测 ID
          <input v-model="intervalFilterId" type="number" min="1" placeholder="留空查看全部" />
        </label>
        <button class="btn" type="button" @click="loadIntervals">按观测筛选</button>
      </div>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>观测 ID</th><th>来源文本</th><th>区间起</th><th>区间止</th>
              <th>总分钟</th><th>分日分钟（可复算）</th><th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in intervals" :key="row.id">
              <td>{{ row.observation_id }}</td>
              <td>{{ row.source_text }}</td>
              <td>{{ row.start_at }}</td>
              <td>{{ row.end_at }}</td>
              <td>{{ row.total_minutes }}</td>
              <td>
                <span v-for="day in row.daily_segments" :key="day.date" class="day-chip">
                  {{ day.date }}：{{ day.minutes }} 分钟
                </span>
              </td>
              <td><span class="status-tag">{{ row.interval_status }}</span></td>
            </tr>
            <tr v-if="!intervals.length">
              <td colspan="7" class="empty-state">暂无有效区间，请先执行迁移或使用带日期录入。</td>
            </tr>
          </tbody>
        </table>
      </div>

      <h3 class="panel-title">日统计区间依据（分析员选取后到数据分析页提交请求）</h3>
      <div class="toolbar">
        <label class="inline-filter">开始日期 <input v-model="basisStart" type="date" /></label>
        <label class="inline-filter">结束日期 <input v-model="basisEnd" type="date" /></label>
        <button class="btn primary" type="button" @click="loadBasis">查询日依据</button>
      </div>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>日期</th><th>观测 ID</th><th>关联区间</th><th>当日片段</th>
              <th>分钟</th><th>关联统计签发状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in basis" :key="`${row.date}-${row.interval_id}`">
              <td>{{ row.date }}</td>
              <td>{{ row.observation_id }}</td>
              <td>
                <button class="link" type="button" @click="openLinkedInterval(row.interval_id)">
                  #{{ row.interval_id }}
                </button>
              </td>
              <td>{{ row.start_at }} → {{ row.end_at }}</td>
              <td>{{ row.minutes }}</td>
              <td>
                <span v-if="row.issue_status_of_stats.length">
                  {{ row.issue_status_of_stats.join('、') }}
                </span>
                <span v-else class="muted">尚未纳入统计</span>
              </td>
            </tr>
            <tr v-if="!basis.length">
              <td colspan="6" class="empty-state">所选日期内没有可复算的有效区间。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 2. 迁移管理 -->
    <div v-if="activeTab === 'migration'" class="panel">
      <div class="toolbar">
        <button class="btn primary" type="button" :disabled="busy" @click="openRun">开启迁移轮次</button>
        <button class="btn" type="button" :disabled="busy || !currentProcessingRun" @click="completeCurrentRun">
          完成当前轮次
        </button>
        <button class="btn ghost" type="button" @click="loadRuns">刷新轮次</button>
        <span v-if="currentProcessingRun" class="info-text">
          处理中轮次 #{{ currentProcessingRun.id }}（期间可在「观测更正」页受理旧客户端更正）
        </span>
      </div>

      <div v-if="lastReceipt" class="receipt-card">
        <h3 class="panel-title">
          最近一轮回执 #{{ lastReceipt.run_id }}
          <span :class="lastReceipt.can_issue ? 'ok-pill' : 'warn-pill'">
            {{ lastReceipt.can_issue ? '本轮可签发' : '本轮不可签发' }}
          </span>
        </h3>
        <div class="summary-grid">
          <span v-for="(value, key) in lastReceipt.summary" :key="key" class="summary-item">
            {{ receiptLabels[key] ?? key }}：<strong>{{ value }}</strong>
          </span>
        </div>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>观测 ID</th><th>处理结果</th><th>受影响日期</th>
                <th>本轮可签发</th><th>需重算</th><th>处理期间被更正</th><th>说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in lastReceipt.results" :key="item.observation_id">
                <td>{{ item.observation_id }}</td>
                <td>{{ item.result }}</td>
                <td>{{ item.affected_dates.join('、') || '—' }}</td>
                <td>
                  <span :class="item.can_issue ? 'ok-text' : 'warn-text'">
                    {{ item.can_issue ? '可签发' : '不可签发' }}
                  </span>
                </td>
                <td>
                  <span :class="item.need_recompute ? 'warn-text' : 'muted'">
                    {{ item.need_recompute ? '经办人需重算' : '无需重算' }}
                  </span>
                </td>
                <td>{{ item.changed_during_run ? '是' : '否' }}</td>
                <td>{{ item.reason || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <h3 class="panel-title">历史轮次</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>轮次</th><th>状态</th><th>开启时间</th><th>完成时间</th></tr></thead>
          <tbody>
            <tr v-for="run in runs" :key="run.id">
              <td>#{{ run.id }}</td>
              <td><span class="status-tag">{{ run.run_status }}</span></td>
              <td>{{ run.opened_at }}</td>
              <td>{{ run.completed_at ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 3. 观测录入与更正 -->
    <div v-if="activeTab === 'entry'" class="panel two-col">
      <form class="modal static-modal" @submit.prevent="submitIntervalEntry">
        <h3>带日期区间录入（新版）</h3>
        <p class="muted small">
          起止时间支持「2026-11-20 23:55 至 2026-11-21 00:05」完整日期时间，
          或在有观测日期时填写「23:55 至 00:05」由系统锚定首日、跨午夜自动顺延。
        </p>
        <label class="create-field"><span>观测对象 *</span><input v-model="entryForm.观测对象" required /></label>
        <label class="create-field"><span>行为类型 *</span><input v-model="entryForm.行为类型" required /></label>
        <label class="create-field"><span>起止时间 *</span><input v-model="entryForm.起止时间" required /></label>
        <label class="create-field"><span>观测日期</span><input v-model="entryForm.观测日期" type="date" /></label>
        <label class="create-field"><span>观测人</span><input v-model="entryForm.观测人" /></label>
        <button class="btn primary" type="submit" :disabled="busy">登记并生成区间</button>
      </form>

      <form class="modal static-modal" @submit.prevent="submitCorrection">
        <h3>旧客户端更正开始时刻</h3>
        <p class="muted small">
          迁移处理期间也可受理；回执会区分本轮是否可以签发、经办人是否需要重算受影响日期，
          区间版本由下一轮迁移结算。
        </p>
        <label class="create-field"><span>观测记录 ID *</span><input v-model.number="correctForm.observationId" type="number" min="1" required /></label>
        <label class="create-field"><span>更正后起止时间 *</span><input v-model="correctForm.text" required placeholder="如 23:58 至 00:05" /></label>
        <label class="create-field"><span>观测日期（可选）</span><input v-model="correctForm.observationDate" type="date" /></label>
        <button class="btn primary" type="submit" :disabled="busy">提交更正</button>

        <div v-if="lastCorrectReceipt" class="receipt-card inner">
          <p>受理结果：<strong>{{ lastCorrectReceipt.accepted ? '已受理' : '未受理' }}</strong></p>
          <p>
            本轮签发：
            <span :class="lastCorrectReceipt.can_issue ? 'ok-text' : 'warn-text'">
              {{ lastCorrectReceipt.can_issue ? '可以签发' : '不可以签发（等待下一轮迁移）' }}
            </span>
          </p>
          <p>
            经办人：
            <span :class="lastCorrectReceipt.need_recompute ? 'warn-text' : 'muted'">
              {{ lastCorrectReceipt.need_recompute ? '需要重算受影响日期' : '暂无需重算' }}
            </span>
          </p>
          <p>受影响日期：{{ lastCorrectReceipt.affected_dates.join('、') || '—' }}</p>
          <p v-if="lastCorrectReceipt.during_run_id" class="muted small">
            更正发生在处理中轮次 #{{ lastCorrectReceipt.during_run_id }}
          </p>
        </div>
      </form>
    </div>

    <!-- 4. 无法解析文本 -->
    <div v-if="activeTab === 'unresolved'" class="panel">
      <p class="muted">以下存量文本无法反推出带日期的起止时刻，仍保留原文供查看；不会假定当天，也不纳入任何分钟统计。</p>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>观测 ID</th><th>原始起止时间文本</th><th>观测日期</th><th>原因</th></tr></thead>
          <tbody>
            <tr v-for="row in unresolvedRows" :key="row.observation_id">
              <td>{{ row.observation_id }}</td>
              <td>{{ row.raw_text }}</td>
              <td>{{ row.observation_date ?? '—' }}</td>
              <td>{{ row.reason }}</td>
            </tr>
            <tr v-if="!unresolvedRows.length">
              <td colspan="4" class="empty-state">没有无法解析的存量文本。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 5. 数据分析 -->
    <div v-if="activeTab === 'analysis'" class="panel">
      <form class="analysis-form" @submit.prevent="submitStat">
        <label>分析主题<input v-model="statForm.title" required placeholder="如 雪豹两日观察分钟统计" /></label>
        <label>开始日期<input v-model="statForm.startDate" type="date" required /></label>
        <label>结束日期<input v-model="statForm.endDate" type="date" required /></label>
        <label>观测 ID（逗号分隔，留空取全部）<input v-model="statForm.observationIds" placeholder="如 4,7" /></label>
        <label>分析人<input v-model="statForm.analyst" /></label>
        <button class="btn primary" type="submit" :disabled="busy">提交统计请求</button>
      </form>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>统计</th><th>日期区间</th><th>签发状态</th><th>日分钟合计</th>
              <th>冻结区间版本</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="stat in statistics" :key="stat.id">
              <td>#{{ stat.id }} {{ stat.title }}</td>
              <td>{{ stat.start_date }} 至 {{ stat.end_date }}</td>
              <td>
                <span class="status-tag" :class="stat.issue_status === '已签发' ? 'ok-pill' : stat.issue_status === '需重算' ? 'warn-pill' : ''">
                  {{ stat.issue_status }}
                </span>
                <span v-if="stat.need_recompute" class="warn-text">（需重算）</span>
              </td>
              <td>
                <span v-for="day in stat.daily_totals" :key="day.date" class="day-chip">
                  {{ day.date }}：{{ day.minutes }}
                </span>
              </td>
              <td>
                <button class="link" type="button" @click="selectedStatId = stat.id">
                  查看 {{ stat.interval_snapshots.length }} 个观测时段
                </button>
              </td>
              <td>
                <button
                  class="btn"
                  type="button"
                  :disabled="stat.issue_status !== '待签发' || stat.need_recompute"
                  @click="issueStat(stat.id)"
                >
                  签发
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="selectedStat" class="receipt-card">
        <h3 class="panel-title">
          统计 #{{ selectedStat.id }} 关联原始时段（一份已签发统计中，一个观测时段只按一个完整版本分日）
        </h3>
        <div v-for="snap in selectedStat.interval_snapshots" :key="snap.interval_id" class="snapshot-block">
          <p>
            观测 #{{ snap.observation_id }} · 区间 #{{ snap.interval_id }} · 来源文本「{{ snap.source_text }}」
            <button class="link" type="button" @click="openLinkedInterval(snap.interval_id)">打开原始时段</button>
          </p>
          <table class="data-table inner-table">
            <thead><tr><th>日期</th><th>片段</th><th>分钟</th></tr></thead>
            <tbody>
              <tr v-for="day in snap.daily_segments" :key="day.date">
                <td>{{ day.date }}</td>
                <td>{{ day.start_at }} → {{ day.end_at }}</td>
                <td>{{ day.minutes }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  observationApi,
  type CorrectReceipt,
  type DailyBasisRow,
  type IntervalRow,
  type MigrationOutcome,
  type MigrationRun,
  type StatisticsRow,
  type UnresolvedRow,
} from '@/api/observation'

type TabKey = 'intervals' | 'migration' | 'entry' | 'unresolved' | 'analysis'

const tabs: { key: TabKey; label: string }[] = [
  { key: 'intervals', label: '观测区间与日依据' },
  { key: 'migration', label: '迁移管理' },
  { key: 'entry', label: '录入与更正' },
  { key: 'unresolved', label: '无法解析文本' },
  { key: 'analysis', label: '数据分析' },
]
const receiptLabels: Record<string, string> = {
  total: '观测总数',
  created: '新增区间',
  reused: '沿用已有',
  replaced: '更正替代',
  unresolved: '无法解析',
  need_recompute: '需重算',
  changed_during_run: '处理期间更正',
}

const activeTab = ref<TabKey>('intervals')
const busy = ref(false)
const errorMessage = ref('')
const infoMessage = ref('')

const intervals = ref<IntervalRow[]>([])
const basis = ref<DailyBasisRow[]>([])
const runs = ref<MigrationRun[]>([])
const unresolvedRows = ref<UnresolvedRow[]>([])
const statistics = ref<StatisticsRow[]>([])

const intervalFilterId = ref<number | ''>('')
const basisStart = ref('')
const basisEnd = ref('')
const lastReceipt = ref<MigrationRun['receipt']>(null)
const lastCorrectReceipt = ref<CorrectReceipt | null>(null)
const selectedStatId = ref<number | null>(null)

const entryForm = ref<Record<string, string>>({
  观测对象: '', 行为类型: '', 起止时间: '', 观测日期: '', 观测人: '',
})
const correctForm = ref<{ observationId: number | ''; text: string; observationDate: string }>({
  observationId: '', text: '', observationDate: '',
})
const statForm = ref({
  title: '', startDate: '', endDate: '', observationIds: '', analyst: '',
})

const currentProcessingRun = computed(() =>
  runs.value.find((run) => run.run_status === '处理中') ?? null,
)
const selectedStat = computed(() =>
  statistics.value.find((stat) => stat.id === selectedStatId.value) ?? null,
)

function fail(error: unknown, fallback: string) {
  errorMessage.value = error instanceof Error ? error.message : fallback
  infoMessage.value = ''
}

async function loadIntervals() {
  try {
    const id = intervalFilterId.value === '' ? undefined : Number(intervalFilterId.value)
    intervals.value = (await observationApi.intervals(id)).items
  } catch (error) {
    fail(error, '区间读取失败')
  }
}

async function loadBasis() {
  try {
    basis.value = (await observationApi.dailyBasis({
      start_date: basisStart.value || undefined,
      end_date: basisEnd.value || undefined,
    })).items
  } catch (error) {
    fail(error, '日依据读取失败')
  }
}

async function loadRuns() {
  try {
    runs.value = (await observationApi.listRuns()).items
  } catch (error) {
    fail(error, '迁移轮次读取失败')
  }
}

async function loadUnresolved() {
  try {
    unresolvedRows.value = (await observationApi.unresolved()).items
  } catch (error) {
    fail(error, '无法解析清单读取失败')
  }
}

async function loadStatistics() {
  try {
    statistics.value = (await observationApi.listStatistics()).items
  } catch (error) {
    fail(error, '统计列表读取失败')
  }
}

async function openRun() {
  busy.value = true
  try {
    const result = await observationApi.openRun()
    infoMessage.value = result.message
    await loadRuns()
  } catch (error) {
    fail(error, '开启迁移轮次失败')
  } finally {
    busy.value = false
  }
}

async function completeCurrentRun() {
  const run = currentProcessingRun.value
  if (!run) return
  busy.value = true
  try {
    const result = await observationApi.completeRun(run.id)
    lastReceipt.value = result.receipt
    infoMessage.value = result.message
    await Promise.all([loadRuns(), loadIntervals(), loadBasis(), loadUnresolved(), loadStatistics()])
  } catch (error) {
    fail(error, '完成迁移轮次失败')
  } finally {
    busy.value = false
  }
}

async function submitIntervalEntry() {
  busy.value = true
  try {
    const result = await observationApi.createWithInterval(entryForm.value)
    infoMessage.value = result.interval_meta.interval_created
      ? `${result.message}，已生成区间 #${result.interval_meta.interval_id}`
      : `${result.message}（${result.interval_meta.reason}，原文保留待人工处理）`
    await Promise.all([loadIntervals(), loadUnresolved()])
  } catch (error) {
    fail(error, '录入失败')
  } finally {
    busy.value = false
  }
}

async function submitCorrection() {
  if (correctForm.value.observationId === '') return
  busy.value = true
  try {
    const result = await observationApi.correct(
      Number(correctForm.value.observationId),
      correctForm.value.text,
      correctForm.value.observationDate || undefined,
    )
    lastCorrectReceipt.value = result.receipt
    infoMessage.value = result.message
    await loadRuns()
  } catch (error) {
    fail(error, '更正失败')
  } finally {
    busy.value = false
  }
}

async function submitStat() {
  busy.value = true
  try {
    const ids = statForm.value.observationIds
      .split(',')
      .map((part) => Number(part.trim()))
      .filter((id) => Number.isInteger(id) && id > 0)
    const result = await observationApi.submitStatistics({
      title: statForm.value.title,
      start_date: statForm.value.startDate,
      end_date: statForm.value.endDate,
      observation_ids: ids.length ? ids : undefined,
      analyst: statForm.value.analyst,
    })
    infoMessage.value = result.message
    await loadStatistics()
    selectedStatId.value = result.stat.id
  } catch (error) {
    fail(error, '统计请求失败')
  } finally {
    busy.value = false
  }
}

async function issueStat(statId: number) {
  try {
    await observationApi.issueStatistics(statId)
    infoMessage.value = '统计已签发，版本已冻结'
    await Promise.all([loadStatistics(), loadBasis()])
  } catch (error) {
    fail(error, '签发失败')
  }
}

function openLinkedInterval(intervalId: number) {
  activeTab.value = 'intervals'
  void observationApi.intervals().then((payload) => {
    const target = payload.items.find((row) => row.id === intervalId)
    intervalFilterId.value = target ? target.observation_id : ''
    void loadIntervals()
  })
}

function switchTab(key: TabKey) {
  activeTab.value = key
  errorMessage.value = ''
}

onMounted(() => {
  void Promise.all([
    loadIntervals(),
    loadBasis(),
    loadRuns(),
    loadUnresolved(),
    loadStatistics(),
  ])
})
</script>
