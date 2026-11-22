<script setup>
import { computed, ref } from 'vue'
import { api } from '../api'

const emit = defineEmits(['changed', 'logout'])

const oldPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const error = ref('')
const submitting = ref(false)
const done = ref(false)

const busy = computed(() => submitting.value || done.value)

function byteLength(value) {
  return new TextEncoder().encode(value).length
}

function validate() {
  if (!oldPassword.value) return '请输入当前密码'
  if (!newPassword.value) return '请输入新密码'
  if (!confirmPassword.value) return '请再次输入新密码'
  if (newPassword.value !== confirmPassword.value) return '两次输入的新密码不一致'
  if (newPassword.value === oldPassword.value) return '新密码不能与当前密码相同'
  if (byteLength(newPassword.value) > 72) return '新密码不能超过 72 字节'
  return ''
}

async function submit() {
  if (busy.value) return
  error.value = validate()
  if (error.value) return

  submitting.value = true
  try {
    await api.changePassword(oldPassword.value, newPassword.value)
    oldPassword.value = ''
    newPassword.value = ''
    confirmPassword.value = ''
    done.value = true
    // 让 App.vue 重新调用 /auth/me，以后端状态为准
    emit('changed')
  } catch (e) {
    error.value = e.message || '修改密码失败'
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="login-wrap">
    <form class="login-card" @submit.prevent="submit">
      <h1>首次登录</h1>
      <p class="muted">请先修改初始密码，完成后才能使用系统。</p>

      <input
        v-model="oldPassword"
        type="password"
        placeholder="当前密码"
        autocomplete="current-password"
        :disabled="busy"
        @input="error = ''"
      />
      <input
        v-model="newPassword"
        type="password"
        placeholder="新密码"
        autocomplete="new-password"
        :disabled="busy"
        @input="error = ''"
      />
      <input
        v-model="confirmPassword"
        type="password"
        placeholder="确认新密码"
        autocomplete="new-password"
        :disabled="busy"
        @input="error = ''"
      />

      <p v-if="error" class="login-error">{{ error }}</p>
      <p v-if="done" class="muted">密码已修改，正在重新加载账号信息…</p>

      <button v-if="!done" class="btn btn-primary" type="submit" :disabled="busy">
        {{ submitting ? '提交中…' : '确认修改' }}
      </button>
      <button v-else class="btn" type="button" @click="emit('changed')">
        重新检查
      </button>
      <button class="ghost-btn" type="button" @click="emit('logout')">
        退出登录
      </button>
    </form>
  </div>
</template>

<style scoped>
.login-card .ghost-btn {
  margin-top: 8px;
}
</style>
