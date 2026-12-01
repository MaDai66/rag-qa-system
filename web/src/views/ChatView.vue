<script setup>
import { computed, nextTick, onMounted, ref } from 'vue'
import { api } from '../api'
import { notify } from '../toast'
import { parseBlocks } from '../markdown'
import RichText from '../components/RichText.vue'

const props = defineProps({
  collectionId: { type: String, default: '' },
  userId: { type: String, default: '' },
})

const messages = ref([])
const draft = ref('')
const sending = ref(false)
const scroller = ref(null)
const popup = ref(null)
// 回答模式：chat = 原有 /chat/，agent = /agent/chat。
// 切换只影响下一次发送，不清空已有消息，也不改动普通聊天的状态。
const mode = ref('chat')

const canSend = computed(() => {
  if (!props.userId || sending.value) return false
  // Agent 模式不强制选知识库：没有知识库授权的学生也能问本人成绩
  return mode.value === 'agent' || !!props.collectionId
})

const placeholder = computed(() => {
  if (!props.userId) return '先选择一个用户'
  if (mode.value === 'agent') {
    return 'Agent 模式：自动选择相关知识库，也可查本人成绩，Enter 发送'
  }
  if (!props.collectionId) return '先在左侧选择一个知识库'
  return '向当前知识库提问，Enter 发送，Shift + Enter 换行'
})

const busyText = computed(() => (mode.value === 'agent' ? 'Agent 处理中…' : '检索中…'))

// 只给已知工具配一个中文名，工具名本身仍按后端返回值原样展示
const TOOL_LABELS = {
  search_knowledge_base: '知识库检索',
  get_my_scores: '本人成绩',
  get_my_gpa_trend: 'GPA 趋势',
  get_my_ranking_trend: '排名趋势',
  get_semester_rankings: '学期排名',
  get_score_stats: '成绩统计',
}

function toolLabel(name) {
  return TOOL_LABELS[name] || ''
}

function formatMs(value) {
  const ms = Number(value)
  if (!Number.isFinite(ms)) return ''
  return ms >= 1000 ? (ms / 1000).toFixed(2) + 's' : Math.round(ms) + 'ms'
}

function setMode(next) {
  if (sending.value) return
  mode.value = next
}

function textOf(content) {
  if (typeof content === 'string') return content
  if (Array.isArray(content)) {
    return content.map((p) => (typeof p === 'string' ? p : p?.text || '')).join('')
  }
  return content == null ? '' : String(content)
}

function toView(m) {
  if (!m || typeof m !== 'object') return null
  const role = m.type === 'human' ? 'user' : m.type === 'ai' ? 'assistant' : null
  if (!role) return null
  const content = textOf(m.content)
  return {
    role,
    // 历史接口会返回 Agent 的最终问答，但目前不返回回答模式或工具调用记录。
    mode: 'chat',
    content,
    // 模型的回答是 Markdown，用户输入和报错不是，只给回答解析
    blocks: role === 'assistant' ? parseBlocks(content) : [],
    sources: m.response_metadata?.file_info_list || [],
    trace: [],
  }
}

async function loadHistory() {
  if (!props.userId) return
  try {
    const raw = await api.history()
    messages.value = (raw || []).map(toView).filter(Boolean)
    scrollToEnd()
  } catch (e) {
    notify(e.message, 'error')
  }
}

function scrollToEnd() {
  nextTick(() => {
    const el = scroller.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

function autosize(e) {
  const el = e.target
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 180) + 'px'
}

async function send() {
  if (!canSend.value) return
  const text = draft.value.trim()
  if (!text) return
  // 固定在发送这一刻的模式：请求途中切模式不会改变这次请求的解释
  const currentMode = mode.value

  messages.value.push({
    role: 'user', mode: currentMode, content: text, blocks: [], sources: [], trace: [],
  })
  draft.value = ''
  sending.value = true
  scrollToEnd()

  try {
    const res = currentMode === 'agent'
      ? await api.agentChat(text)
      : await api.chat(text, props.collectionId)
    const content = textOf(res?.content)
    messages.value.push({
      role: 'assistant',
      mode: currentMode,
      content,
      blocks: parseBlocks(content),
      sources: res?.file_info_list || [],
      scoreSources: currentMode === 'agent' ? (res?.score_sources || []) : [],
      trace: currentMode === 'agent' ? (res?.tool_trace || []) : [],
    })
  } catch (e) {
    // 401 已由 api.js 清 token 并切回登录页；403/502/503 直接展示后端 message
    messages.value.push({
      role: 'error', mode: currentMode, content: e.message, blocks: [], sources: [], trace: [],
    })
  } finally {
    sending.value = false
    scrollToEnd()
  }
}

function onKeydown(e) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    send()
  }
}

async function openSource(s) {
  try {
    const chunk = await api.getChunk(s.chunk_id)
    popup.value = { title: s.file_name, content: chunk?.context || '（这一段没有正文）' }
  } catch (e) {
    notify(e.message, 'error')
  }
}

async function clearHistory() {
  if (!props.userId) return
  if (!confirm('清空这个用户的全部对话记录？')) return
  try {
    await api.clearHistory()
    messages.value = []
  } catch (e) {
    notify(e.message, 'error')
  }
}

onMounted(loadHistory)
</script>

<template>
  <section class="chat">
    <div ref="scroller" class="chat-list">
      <div class="chat-inner">
        <div v-if="!messages.length" class="placeholder">
          <span>{{ placeholder }}</span>
          <span v-if="collectionId">回答下面会列出引用的文档，点开能看原文</span>
        </div>

        <div v-for="(m, i) in messages" :key="i" class="msg" :class="m.role">
          <div class="msg-label">
            {{ m.role === 'user' ? '你'
              : m.role === 'assistant' ? (m.mode === 'agent' ? 'Agent' : '回答')
              : '出错了' }}
          </div>
          <div v-if="m.role === 'assistant'" class="msg-body rich">
            <RichText :blocks="m.blocks" />
          </div>
          <div v-else class="msg-body">{{ m.content }}</div>

          <!-- 工具轨迹只展示后端 tool_trace 的实际内容，不根据回答推测 -->
          <div v-if="m.role === 'assistant' && m.mode === 'agent'" class="trace">
            <div class="trace-head">工具调用</div>
            <div v-if="!m.trace.length" class="trace-empty">本轮没有调用工具</div>
            <ul v-else class="trace-list">
              <li v-for="(t, k) in m.trace" :key="k" class="trace-item">
                <span class="trace-name">{{ t.tool }}</span>
                <span v-if="toolLabel(t.tool)" class="trace-alias">{{ toolLabel(t.tool) }}</span>
                <span class="trace-status" :class="t.ok ? 'ok' : 'fail'">
                  {{ t.ok ? '成功' : '失败' }}
                </span>
                <span v-if="formatMs(t.elapsed_ms)" class="trace-ms">{{ formatMs(t.elapsed_ms) }}</span>
                <span v-if="t.summary" class="trace-summary">{{ t.summary }}</span>
              </li>
            </ul>
          </div>

          <div v-if="m.scoreSources?.length" class="sources">
            <span class="sources-label">成绩来源</span>
            <ul>
              <li v-for="(s, j) in m.scoreSources" :key="j">
                {{ s.semester_code }} · 成绩导入记录 · 工作表 {{ s.source_sheet }} · 第 {{ s.source_row }} 行
              </li>
            </ul>
          </div>

          <div v-if="m.sources.length" class="sources">
            <span class="sources-label">引用</span>
            <button
              v-for="(s, j) in m.sources"
              :key="j"
              class="source-chip"
              :title="s.file_name"
              @click="openSource(s)"
            >
              {{ s.file_name }}
            </button>
          </div>
        </div>

        <div v-if="sending" class="msg">
          <div class="msg-label">{{ mode === 'agent' ? 'Agent' : '回答' }}</div>
          <div class="msg-body muted">{{ busyText }}</div>
        </div>
      </div>
    </div>

    <div class="composer">
      <div class="composer-inner">
        <div class="composer-box">
          <textarea
            v-model="draft"
            :placeholder="placeholder"
            :disabled="!canSend"
            @input="autosize"
            @keydown="onKeydown"
          ></textarea>
          <div class="composer-bar">
            <div class="mode-switch" role="group" aria-label="回答模式">
              <button
                :class="{ on: mode === 'chat' }"
                :disabled="sending"
                @click="setMode('chat')"
              >普通</button>
              <button
                :class="{ on: mode === 'agent' }"
                :disabled="sending"
                @click="setMode('agent')"
              >Agent</button>
            </div>
            <span class="composer-tip"></span>
            <button class="btn" @click="clearHistory">清空对话</button>
            <button class="btn btn-primary" :disabled="!canSend || !draft.trim()" @click="send">
              {{ sending ? '发送中' : '发送' }}
            </button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="popup" class="modal-mask" @click.self="popup = null">
      <div class="modal">
        <div class="modal-head">
          <h2>{{ popup.title }}</h2>
          <button class="close-btn" @click="popup = null">×</button>
        </div>
        <div class="modal-body">{{ popup.content }}</div>
      </div>
    </div>
  </section>
</template>
