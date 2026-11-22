<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { notify } from '../toast'

// S7-B：成绩专业映射审核管理。
// 列表/详情依赖后端成绩查询权限，批准/拒绝依赖后端 require_db_admin；
// 前端只做展示与交互，状态只能由后端 PATCH 接口变更，本地不伪造任何成功。

const props = defineProps({
  role: { type: String, default: 'member' },
})

const rows = ref([])
const loading = ref(false)
const loadFailed = ref(false)
const statusFilter = ref('')
const actingId = ref(null)
const detail = ref(null)
const detailOpen = ref(false)
let loadSeq = 0

const isAdmin = computed(() => props.role === 'admin')

const counts = computed(() => ({
  total: rows.value.length,
  approved: rows.value.filter((r) => r.status === 'approved').length,
  pending: rows.value.filter((r) => r.status === 'pending').length,
  rejected: rows.value.filter((r) => r.status === 'rejected').length,
}))

const STATUS_TEXT = { pending: '待审核', approved: '已批准', rejected: '已拒绝' }

function statusText(s) {
  return STATUS_TEXT[s] || s || '-'
}

function fmtTime(t) {
  return t ? String(t).replace('T', ' ').slice(0, 16) : '-'
}

async function load() {
  const seq = ++loadSeq
  const status = statusFilter.value || undefined
  loading.value = true
  loadFailed.value = false
  try {
    const data = (await api.listMajorMappings(status)) || []
    if (seq !== loadSeq) return
    rows.value = data
  } catch (e) {
    if (seq !== loadSeq) return
    rows.value = []
    loadFailed.value = true
    notify(e.message, 'error')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function setFilter(s) {
  statusFilter.value = s
  load()
}

async function openDetail(row) {
  try {
    detail.value = await api.getMajorMapping(row.id)
    detailOpen.value = true
  } catch (e) {
    notify(e.message, 'error')
  }
}

async function review(row, target) {
  const action = target === 'approved' ? '批准' : '拒绝'
  if (!confirm(
    `确认${action}映射？\n原始专业：${row.raw_major}\n标准专业：${row.canonical_major}`
  )) return
  actingId.value = row.id
  try {
    await api.reviewMajorMapping(row.id, {
      status: target,
      expected_status: 'pending',
      canonical_major: row.canonical_major,
      remark: `管理员界面${action}`,
    })
    notify(`已${action}：${row.raw_major}`, 'success')
    await load()
    if (detailOpen.value && detail.value?.mapping?.id === row.id) {
      await openDetail(row)
    }
  } catch (e) {
    notify(e.message, 'error')
  } finally {
    actingId.value = null
  }
}

onMounted(load)
</script>

<template>
  <section class="mapping">
    <div class="mapping-inner">
      <div class="mapping-head">
        <div>
          <h2 class="mapping-title">成绩专业映射管理</h2>
          <p class="muted">
            管理原始专业名称与标准专业名称之间的映射关系。只有管理员可以执行审核操作，
            未审核（pending）的映射不参与专业归一。
          </p>
        </div>
        <button class="btn" :disabled="loading" @click="load">刷新</button>
      </div>

      <div class="mapping-stats">
        <div class="stat"><span class="stat-num">{{ counts.total }}</span><span class="muted">总数</span></div>
        <div class="stat"><span class="stat-num ok">{{ counts.approved }}</span><span class="muted">已批准</span></div>
        <div class="stat"><span class="stat-num warn">{{ counts.pending }}</span><span class="muted">待审核</span></div>
        <div class="stat"><span class="stat-num bad">{{ counts.rejected }}</span><span class="muted">已拒绝</span></div>
      </div>

      <div class="mapping-filters">
        <button
          v-for="f in [{ v: '', t: '全部' }, { v: 'pending', t: '待审核' }, { v: 'approved', t: '已批准' }, { v: 'rejected', t: '已拒绝' }]"
          :key="f.v"
          class="chip"
          :class="{ on: statusFilter === f.v }"
          @click="setFilter(f.v)"
        >{{ f.t }}</button>
      </div>

      <div v-if="loading" class="muted" style="padding: 18px 0">读取中…</div>
      <div v-else-if="loadFailed" class="muted" style="padding: 18px 0">
        映射列表加载失败，请重试
      </div>
      <div v-else-if="!rows.length" class="muted" style="padding: 18px 0">
        没有符合条件的映射记录
      </div>

      <table v-else class="files mapping-table">
        <thead>
          <tr>
            <th style="width: 150px">原始专业</th>
            <th style="width: 150px">标准专业</th>
            <th style="width: 100px">状态</th>
            <th style="width: 170px">审核人</th>
            <th style="width: 150px">审核时间</th>
            <th style="width: 180px"></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.id">
            <td>{{ r.raw_major }}</td>
            <td>{{ r.canonical_major }}</td>
            <td><span class="status-tag" :class="r.status">{{ statusText(r.status) }}</span></td>
            <td class="muted">{{ r.reviewed_by || '-' }}</td>
            <td class="muted">{{ fmtTime(r.reviewed_at) }}</td>
            <td class="actions">
              <button @click="openDetail(r)">详情</button>
              <template v-if="isAdmin && r.status === 'pending'">
                <button
                  class="ok-btn"
                  :disabled="actingId === r.id"
                  @click="review(r, 'approved')"
                >批准</button>
                <button
                  class="danger"
                  :disabled="actingId === r.id"
                  @click="review(r, 'rejected')"
                >拒绝</button>
              </template>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="detailOpen && detail" class="modal-mask" @click.self="detailOpen = false">
      <div class="modal mapping-modal">
        <div class="modal-head">
          <h2>映射详情</h2>
          <button class="close-btn" @click="detailOpen = false">×</button>
        </div>
        <div class="modal-body">
          <table class="files">
            <tbody>
              <tr><th style="width: 110px">原始专业</th><td>{{ detail.mapping.raw_major }}</td></tr>
              <tr><th>标准专业</th><td>{{ detail.mapping.canonical_major }}</td></tr>
              <tr><th>状态</th><td>
                <span class="status-tag" :class="detail.mapping.status">
                  {{ statusText(detail.mapping.status) }}
                </span>
              </td></tr>
              <tr><th>备注</th><td>{{ detail.mapping.remark || '-' }}</td></tr>
              <tr><th>审核人</th><td>{{ detail.mapping.reviewed_by || '-' }}</td></tr>
              <tr><th>审核时间</th><td>{{ fmtTime(detail.mapping.reviewed_at) }}</td></tr>
            </tbody>
          </table>

          <h3 class="mapping-subtitle">审核历史</h3>
          <div v-if="!detail.audit_history.length" class="muted">暂无审核记录</div>
          <table v-else class="files">
            <thead>
              <tr>
                <th>变更</th>
                <th>专业变更</th>
                <th>审核人</th>
                <th style="width: 150px">时间</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="h in detail.audit_history" :key="h.id">
                <td>{{ statusText(h.old_status) }} → {{ statusText(h.new_status) }}</td>
                <td>{{ h.old_canonical_major || '-' }} → {{ h.new_canonical_major || '-' }}</td>
                <td class="muted">{{ h.reviewer_id || '-' }}</td>
                <td class="muted">{{ fmtTime(h.reviewed_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </section>
</template>
