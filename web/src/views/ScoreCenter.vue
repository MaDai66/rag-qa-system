<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'

// S6-B：学生个人成绩中心。学号以 /auth/me 返回的 bound_student_id 为准。

const METRIC_FIELDS = [
  'total_score', 'gpa', 'gpa_100', 'de_weighted', 'zhi_weighted',
  'ti_weighted', 'lao_weighted', 'mei_weighted', 'extra',
]

const METRIC_COLUMNS = [
  ['total_score', '总分'],
  ['gpa', 'GPA'],
  ['gpa_100', 'GPA（百分制）'],
  ['de_weighted', '德育加权'],
  ['zhi_weighted', '智育加权'],
  ['ti_weighted', '体育加权'],
  ['lao_weighted', '劳育加权'],
  ['mei_weighted', '美育加权'],
  ['extra', '其他加分'],
]

const RECORD_FIELDS = [
  ['total_score', '综合测评总分'],
  ['gpa', 'GPA'],
  ['gpa_100', '百分制 GPA'],
  ['rank_raw', 'Excel 原始名次'],
  ['de_base', '德育基础分'],
  ['de_bonus', '德育加分'],
  ['de_penalty', '德育扣分'],
  ['de_total', '德育总分'],
  ['de_weighted', '德育加权'],
  ['zhi_weighted', '智育加权'],
  ['ti_base', '体育基础分'],
  ['ti_weighted', '体育加权'],
  ['lao_base', '劳育基础分'],
  ['lao_weighted', '劳育加权'],
  ['mei_base', '美育基础分'],
  ['mei_weighted', '美育加权'],
  ['extra', '其他加分'],
  ['makeup_count', '补考门数'],
  ['scholarship', '奖学金'],
  ['prev_gpa', '上学期 GPA'],
  ['gpa_delta', 'GPA 变化'],
  ['progress_scholarship', '进步奖学金'],
  ['enlist_date', '入伍时间'],
  ['remark', '备注'],
  ['class_name_snapshot', '班级'],
  ['major_snapshot', '专业'],
  ['grade_snapshot', '年级'],
]

const boundSid = ref('')
const identityLoading = ref(true)
const identityError = ref('')
const mustChange = ref(false)
const noBinding = ref(false)

const profile = ref(null)
const semesters = ref([])
const selectedCode = ref('')
const semesterRecord = ref(null)
const gpaTrend = ref([])
const rankingTrend = ref([])
const metrics = ref([])
const scholarships = ref([])
let semesterRequestSeq = 0

const sectionLoading = reactive({
  profile: false, semesters: false, semester: false,
  gpa: false, ranking: false, metrics: false, scholarships: false,
})
const sectionError = reactive({
  profile: '', semesters: '', semester: '',
  gpa: '', ranking: '', metrics: '', scholarships: '',
})

function display(value) {
  if (value === null || value === undefined || value === '') return '--'
  return String(value)
}

function errorText(e, fallback) {
  const message = (e && e.message) || fallback
  if (message.includes('首次登录')) return '首次登录需先修改初始密码。'
  return message
}

const profileStudent = computed(() => (profile.value && profile.value.student) || null)

// 最近学期以学生自己的成绩记录为准；不能拿全局最新学期去套旧记录。
const latestRecord = computed(() => {
  const records = (profile.value && profile.value.records) || []
  return records.length ? records[records.length - 1] : null
})

const latestCode = computed(() => (
  latestRecord.value ? latestRecord.value.semester_code : ''
))

const latestRanking = computed(() => (
  rankingTrend.value.find((r) => r.semester_code === latestCode.value) || null
))

const latestGpa = computed(() => (
  gpaTrend.value.find((r) => r.semester_code === latestCode.value) || null
))

const overview = computed(() => ({
  semester: latestCode.value || '--',
  totalScore: latestRecord.value ? latestRecord.value.total_score : null,
  gpa: latestRecord.value ? latestRecord.value.gpa : null,
  rank: latestRanking.value
    ? (latestRanking.value.calc_rank ?? latestRecord.value?.rank_raw ?? null)
    : (latestRecord.value?.rank_raw ?? null),
  gpaRank: latestGpa.value ? latestGpa.value.gpa_rank : null,
  scopeTotal: latestRanking.value?.scope_total ?? latestGpa.value?.scope_total ?? null,
}))

function buildChart(rows, key, higherIsBetter) {
  const values = rows
    .map((row) => ({ code: row.semester_code, value: row[key] }))
    .filter((item) => item.value !== null && item.value !== undefined)
    .map((item) => ({ ...item, value: Number(item.value) }))

  if (!values.length) return { points: [], polyline: '', min: null, max: null }

  const W = 560
  const H = 200
  const P = 32
  const nums = values.map((item) => item.value)
  const min = Math.min(...nums)
  const max = Math.max(...nums)
  const span = max - min || 1
  const step = values.length > 1 ? (W - 2 * P) / (values.length - 1) : 0

  const points = values.map((item, index) => {
    const ratio = (item.value - min) / span
    const y = higherIsBetter
      ? H - P - ratio * (H - 2 * P)
      : P + ratio * (H - 2 * P)
    const x = values.length > 1 ? P + index * step : W / 2
    return { x, y, label: item.code, value: item.value }
  })

  return {
    points,
    polyline: points.map((p) => `${p.x},${p.y}`).join(' '),
    min,
    max,
  }
}

const gpaChart = computed(() => buildChart(gpaTrend.value, 'gpa', true))
const rankingChart = computed(() => buildChart(rankingTrend.value, 'calc_rank', false))

async function loadProfile() {
  if (!boundSid.value) return
  sectionLoading.profile = true
  sectionError.profile = ''
  try {
    profile.value = await api.getStudentProfile(boundSid.value)
  } catch (e) {
    profile.value = null
    sectionError.profile = errorText(e, '个人档案加载失败')
  } finally {
    sectionLoading.profile = false
  }
}

async function loadSemesters() {
  if (!boundSid.value) return
  sectionLoading.semesters = true
  sectionError.semesters = ''
  try {
    semesters.value = (await api.listSemesters()) || []
    if (semesters.value.length) {
      const ownLatest = latestCode.value
      const hasOwn = semesters.value.some((s) => s.semester_code === ownLatest)
      selectedCode.value = hasOwn
        ? ownLatest
        : semesters.value[semesters.value.length - 1].semester_code
      await loadSemesterRecord()
    } else {
      selectedCode.value = ''
      semesterRecord.value = null
    }
  } catch (e) {
    semesters.value = []
    sectionError.semesters = errorText(e, '学期列表加载失败')
  } finally {
    sectionLoading.semesters = false
  }
}

async function loadSemesterRecord() {
  if (!boundSid.value || !selectedCode.value) return
  const code = selectedCode.value
  const seq = ++semesterRequestSeq
  sectionLoading.semester = true
  sectionError.semester = ''
  try {
    const data = await api.getStudentSemester(boundSid.value, code)
    if (seq !== semesterRequestSeq || selectedCode.value !== code) return
    semesterRecord.value = data || null
  } catch (e) {
    if (seq !== semesterRequestSeq || selectedCode.value !== code) return
    semesterRecord.value = null
    sectionError.semester = errorText(e, '该学期成绩加载失败')
  } finally {
    if (seq === semesterRequestSeq) sectionLoading.semester = false
  }
}

async function loadGpaTrend() {
  if (!boundSid.value) return
  sectionLoading.gpa = true
  sectionError.gpa = ''
  try {
    gpaTrend.value = (await api.getGpaTrend(boundSid.value)) || []
  } catch (e) {
    gpaTrend.value = []
    sectionError.gpa = errorText(e, 'GPA 趋势加载失败')
  } finally {
    sectionLoading.gpa = false
  }
}

async function loadRankingTrend() {
  if (!boundSid.value) return
  sectionLoading.ranking = true
  sectionError.ranking = ''
  try {
    rankingTrend.value = (await api.getRankingTrend(boundSid.value)) || []
  } catch (e) {
    rankingTrend.value = []
    sectionError.ranking = errorText(e, '排名趋势加载失败')
  } finally {
    sectionLoading.ranking = false
  }
}

async function loadMetrics() {
  if (!boundSid.value) return
  sectionLoading.metrics = true
  sectionError.metrics = ''
  try {
    metrics.value = (await api.getStudentMetrics(boundSid.value, METRIC_FIELDS)) || []
  } catch (e) {
    metrics.value = []
    sectionError.metrics = errorText(e, '成绩指标加载失败')
  } finally {
    sectionLoading.metrics = false
  }
}

async function loadScholarships() {
  if (!boundSid.value) return
  sectionLoading.scholarships = true
  sectionError.scholarships = ''
  try {
    scholarships.value = (await api.getScholarships(boundSid.value)) || []
  } catch (e) {
    scholarships.value = []
    sectionError.scholarships = errorText(e, '奖学金加载失败')
  } finally {
    sectionLoading.scholarships = false
  }
}

async function loadAll() {
  // 先拿到学生自己的成绩记录，学期下拉框才能按本人最近学期默认选中。
  await loadProfile()
  await Promise.all([
    loadSemesters(),
    loadGpaTrend(),
    loadRankingTrend(),
    loadMetrics(),
    loadScholarships(),
  ])
}

async function init() {
  identityLoading.value = true
  identityError.value = ''
  mustChange.value = false
  noBinding.value = false
  boundSid.value = ''
  profile.value = null
  semesters.value = []
  selectedCode.value = ''
  semesterRecord.value = null
  gpaTrend.value = []
  rankingTrend.value = []
  metrics.value = []
  scholarships.value = []

  let sid = ''
  try {
    const me = await api.me()
    if (me && me.must_change_password) {
      mustChange.value = true
      return
    }
    sid = (me && me.bound_student_id) || ''
  } catch (e) {
    identityError.value = errorText(e, '登录身份读取失败')
    return
  } finally {
    identityLoading.value = false
  }

  if (!sid) {
    noBinding.value = true
    return
  }
  boundSid.value = sid
  await loadAll()
}

function refresh() {
  if (boundSid.value) loadAll()
  else init()
}

onMounted(init)
</script>

<template>
  <section class="score-center">
    <div class="center-inner">
      <div class="center-head">
        <div>
          <h2 class="center-title">成绩中心</h2>
          <p class="muted">查看本人学期成绩、GPA 与排名趋势、指标和奖学金记录。</p>
        </div>
        <button class="btn" :disabled="identityLoading" @click="refresh">刷新</button>
      </div>

      <div v-if="identityLoading" class="panel muted">正在读取账号信息…</div>
      <div v-else-if="identityError" class="panel section-error">
        <span>{{ identityError }}</span>
        <button class="btn" @click="init">重试</button>
      </div>
      <div v-else-if="mustChange" class="panel section-error">
        请先完成首次登录改密，再查看成绩。
        <button class="btn" @click="init">重试</button>
      </div>
      <div v-else-if="noBinding" class="panel muted">
        当前账号未绑定学号，请联系管理员创建学生账号或完成学号绑定。
      </div>

      <template v-else>
        <div class="panel">
          <h3>个人信息</h3>
          <div v-if="sectionLoading.profile" class="muted">读取中…</div>
          <div v-else-if="sectionError.profile" class="section-error">
            <span>{{ sectionError.profile }}</span>
            <button class="btn" @click="loadProfile">重试</button>
          </div>
          <div v-else-if="profileStudent" class="info-grid">
            <div><span class="muted">姓名</span><strong>{{ display(profileStudent.student_name) }}</strong></div>
            <div><span class="muted">学号</span><strong>{{ display(profileStudent.student_id) }}</strong></div>
            <div><span class="muted">专业</span><strong>{{ display(profileStudent.major) }}</strong></div>
            <div><span class="muted">年级</span><strong>{{ display(profileStudent.grade) }}</strong></div>
            <div><span class="muted">班级</span><strong>{{ display(profileStudent.class_name) }}</strong></div>
          </div>
          <div v-else class="muted">暂无个人信息</div>
        </div>

        <div class="overview-grid">
          <div class="overview-card">
            <span class="muted">最近学期</span>
            <strong>{{ overview.semester }}</strong>
          </div>
          <div class="overview-card">
            <span class="muted">综合测评总分</span>
            <strong>{{ display(overview.totalScore) }}</strong>
          </div>
          <div class="overview-card">
            <span class="muted">GPA</span>
            <strong>{{ display(overview.gpa) }}</strong>
          </div>
          <div class="overview-card">
            <span class="muted">综合名次</span>
            <strong>{{ display(overview.rank) }}</strong>
            <small v-if="overview.scopeTotal" class="muted">/ {{ overview.scopeTotal }} 人</small>
          </div>
          <div class="overview-card">
            <span class="muted">GPA 名次</span>
            <strong>{{ display(overview.gpaRank) }}</strong>
          </div>
        </div>

        <div class="panel">
          <div class="section-head">
            <div>
              <h3>学期成绩</h3>
              <p class="muted">切换学期只加载该学期成绩。</p>
            </div>
            <select v-model="selectedCode" :disabled="!semesters.length" @change="loadSemesterRecord">
              <option value="" disabled>选择学期</option>
              <option v-for="s in semesters" :key="s.semester_code" :value="s.semester_code">
                {{ s.semester_name }}（{{ s.semester_code }}）
              </option>
            </select>
          </div>
          <div v-if="sectionError.semesters" class="section-error">
            <span>{{ sectionError.semesters }}</span>
            <button class="btn" @click="loadSemesters">重试</button>
          </div>
          <div v-else-if="sectionLoading.semesters || sectionLoading.semester" class="muted">读取中…</div>
          <div v-else-if="sectionError.semester" class="section-error">
            <span>{{ sectionError.semester }}</span>
            <button class="btn" @click="loadSemesterRecord">重试</button>
          </div>
          <div v-else-if="!semesters.length" class="muted">暂无学期数据</div>
          <div v-else-if="!semesterRecord" class="muted">暂无该学期成绩</div>
          <table v-else class="files">
            <thead>
              <tr><th>项目</th><th>值</th><th>项目</th><th>值</th></tr>
            </thead>
            <tbody>
              <template v-for="(pair, idx) in RECORD_FIELDS" :key="pair[0]">
                <tr v-if="idx % 2 === 0">
                  <td class="muted">{{ pair[1] }}</td>
                  <td>{{ display(semesterRecord[pair[0]]) }}</td>
                  <td class="muted">{{ RECORD_FIELDS[idx + 1] ? RECORD_FIELDS[idx + 1][1] : '' }}</td>
                  <td>{{ RECORD_FIELDS[idx + 1] ? display(semesterRecord[RECORD_FIELDS[idx + 1][0]]) : '' }}</td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>

        <div class="trend-grid">
          <div class="panel">
            <div class="section-head">
              <div>
                <h3>GPA 趋势</h3>
                <p class="muted">GPA 越高越靠上；少于两个有效点显示表格。</p>
              </div>
            </div>
            <div v-if="sectionLoading.gpa" class="muted">读取中…</div>
            <div v-else-if="sectionError.gpa" class="section-error">
              <span>{{ sectionError.gpa }}</span>
              <button class="btn" @click="loadGpaTrend">重试</button>
            </div>
            <template v-else-if="gpaChart.points.length >= 2">
              <div class="chart-range muted">
                最高 {{ display(gpaChart.max) }} · 最低 {{ display(gpaChart.min) }}
              </div>
              <svg class="trend-svg" viewBox="0 0 560 200" role="img">
                <polyline :points="gpaChart.polyline" fill="none" stroke="#1f3864" stroke-width="2" />
                <circle
                  v-for="p in gpaChart.points"
                  :key="p.label"
                  :cx="p.x"
                  :cy="p.y"
                  r="3.5"
                  fill="#1f3864"
                >
                  <title>{{ p.label }}：{{ p.value }}</title>
                </circle>
              </svg>
            </template>
            <div v-else-if="!gpaTrend.length" class="muted">暂无 GPA 趋势数据</div>
            <table v-else class="files">
              <thead><tr><th>学期</th><th>GPA</th><th>GPA100</th><th>GPA 名次</th><th>分区人数</th></tr></thead>
              <tbody>
                <tr v-for="r in gpaTrend" :key="r.semester_code">
                  <td>{{ r.semester_name }}</td>
                  <td>{{ display(r.gpa) }}</td>
                  <td>{{ display(r.gpa_100) }}</td>
                  <td>{{ display(r.gpa_rank) }}</td>
                  <td>{{ display(r.scope_total) }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="panel">
            <div class="section-head">
              <div>
                <h3>排名趋势</h3>
                <p class="muted">名次数字越小越靠上；同时展示 Excel 原始名次。</p>
              </div>
            </div>
            <div v-if="sectionLoading.ranking" class="muted">读取中…</div>
            <div v-else-if="sectionError.ranking" class="section-error">
              <span>{{ sectionError.ranking }}</span>
              <button class="btn" @click="loadRankingTrend">重试</button>
            </div>
            <template v-else-if="rankingChart.points.length >= 2">
              <div class="chart-range muted">
                最好名次 {{ display(rankingChart.min) }} · 最差名次 {{ display(rankingChart.max) }}
              </div>
              <svg class="trend-svg" viewBox="0 0 560 200" role="img">
                <polyline :points="rankingChart.polyline" fill="none" stroke="#b45309" stroke-width="2" />
                <circle
                  v-for="p in rankingChart.points"
                  :key="p.label"
                  :cx="p.x"
                  :cy="p.y"
                  r="3.5"
                  fill="#b45309"
                >
                  <title>{{ p.label }}：{{ p.value }}</title>
                </circle>
              </svg>
            </template>
            <div v-else-if="!rankingTrend.length" class="muted">暂无排名趋势数据</div>
            <table v-else class="files">
              <thead><tr><th>学期</th><th>总分</th><th>Excel 原始名次</th><th>计算名次</th><th>分区人数</th></tr></thead>
              <tbody>
                <tr v-for="r in rankingTrend" :key="r.semester_code">
                  <td>{{ r.semester_name }}</td>
                  <td>{{ display(r.total_score) }}</td>
                  <td>{{ display(r.rank_raw) }}</td>
                  <td>{{ display(r.calc_rank) }}</td>
                  <td>{{ display(r.scope_total) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div class="panel">
          <div class="section-head">
            <div>
              <h3>成绩指标</h3>
              <p class="muted">来自本人各学期的综合测评字段。</p>
            </div>
          </div>
          <div v-if="sectionLoading.metrics" class="muted">读取中…</div>
          <div v-else-if="sectionError.metrics" class="section-error">
            <span>{{ sectionError.metrics }}</span>
            <button class="btn" @click="loadMetrics">重试</button>
          </div>
          <div v-else-if="!metrics.length" class="muted">暂无成绩指标</div>
          <table v-else class="files">
            <thead>
              <tr>
                <th>学期</th>
                <th v-for="col in METRIC_COLUMNS" :key="col[0]">{{ col[1] }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in metrics" :key="row.semester_code">
                <td>{{ row.semester_name }}</td>
                <td v-for="col in METRIC_COLUMNS" :key="col[0]">{{ display(row[col[0]]) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="panel">
          <div class="section-head">
            <div>
              <h3>奖学金</h3>
              <p class="muted">普通奖学金与进步奖学金记录。</p>
            </div>
          </div>
          <div v-if="sectionLoading.scholarships" class="muted">读取中…</div>
          <div v-else-if="sectionError.scholarships" class="section-error">
            <span>{{ sectionError.scholarships }}</span>
            <button class="btn" @click="loadScholarships">重试</button>
          </div>
          <div v-else-if="!scholarships.length" class="muted">暂无奖学金记录</div>
          <table v-else class="files">
            <thead><tr><th>学期</th><th>奖学金</th><th>进步奖学金</th></tr></thead>
            <tbody>
              <tr v-for="row in scholarships" :key="row.semester_code">
                <td>{{ row.semester_name }}</td>
                <td>{{ display(row.scholarship) }}</td>
                <td>{{ display(row.progress_scholarship) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.score-center {
  padding: 18px 0;
}

.center-inner {
  width: 100%;
  max-width: 1100px;
}

.center-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.center-title {
  margin: 0 0 6px;
  font-size: 17px;
}

.panel {
  margin-bottom: 16px;
  padding: 16px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
}

.panel h3 {
  margin: 0 0 10px;
  font-size: 15px;
}

.section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.section-head p {
  margin: 0;
}

.section-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: #b91c1c;
  font-size: 13px;
}

.info-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 12px;
}

.info-grid span {
  display: block;
  margin-bottom: 2px;
}

.overview-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.overview-card {
  padding: 14px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #f8fafc;
}

.overview-card span {
  display: block;
  margin-bottom: 6px;
}

.overview-card strong {
  display: block;
  color: #1f3864;
  font-size: 20px;
}

.trend-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(420px, 1fr));
  gap: 16px;
}

.trend-svg {
  width: 100%;
  height: 200px;
  border-radius: 6px;
  background: #f8fafc;
}

.chart-range {
  margin-bottom: 6px;
  font-size: 12px;
}

select {
  min-width: 220px;
  padding: 6px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #fff;
}

@media (max-width: 720px) {
  .center-head,
  .section-head,
  .section-error {
    flex-direction: column;
    align-items: flex-start;
  }

  .trend-grid {
    grid-template-columns: 1fr;
  }
}
</style>
