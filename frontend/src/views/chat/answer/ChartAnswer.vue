<script setup lang="ts">
import BaseAnswer from './BaseAnswer.vue'
import { Chat, chatApi, ChatInfo, type ChatMessage, ChatRecord, questionApi } from '@/api/chat.ts'
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import ChartBlock from '@/views/chat/chat-block/ChartBlock.vue'
import JSONBig from 'json-bigint'
import { useI18n } from 'vue-i18n'
import QueryProgress from '../QueryProgress.vue'

const props = withDefaults(
  defineProps<{
    recordId?: number
    chatList?: Array<ChatInfo>
    currentChatId?: number
    currentChat?: ChatInfo
    message?: ChatMessage
    loading?: boolean
    reasoningName: 'sql_answer' | 'chart_answer' | Array<'sql_answer' | 'chart_answer'>
  }>(),
  {
    recordId: undefined,
    chatList: () => [],
    currentChatId: undefined,
    currentChat: () => new ChatInfo(),
    message: undefined,
    loading: false,
  }
)

const emits = defineEmits([
  'finish',
  'error',
  'stop',
  'scrollBottom',
  'update:loading',
  'update:chatList',
  'update:currentChat',
  'update:currentChatId',
])

const index = computed(() => {
  if (props.message?.index) {
    return props.message.index
  }
  if (props.message?.index === 0) {
    return 0
  }
  return -1
})

const _currentChatId = computed({
  get() {
    return props.currentChatId
  },
  set(v) {
    emits('update:currentChatId', v)
  },
})

const _currentChat = computed({
  get() {
    return props.currentChat
  },
  set(v) {
    emits('update:currentChat', v)
  },
})

const _chatList = computed({
  get() {
    return props.chatList
  },
  set(v) {
    emits('update:chatList', v)
  },
})

const _loading = computed({
  get() {
    return props.loading
  },
  set(v) {
    emits('update:loading', v)
  },
})

const stopFlag = ref(false)
const { t } = useI18n()
const progressStage = ref<'prepare' | 'sql' | 'query' | 'chart'>('prepare')
const progressStatus = ref<'idle' | 'running' | 'complete' | 'error' | 'stopped'>('idle')
const historyDurations = ref<ChatRecord['stage_durations']>()
let activeController: AbortController | undefined

async function loadHistoryTimings() {
  const id = props.message?.record?.id
  if (!id) return
  try {
    const usage = await chatApi.get_chart_usage(id)
    historyDurations.value = usage.stage_durations
  } catch {
    // Optional timings must not hide a query result or bypass history permissions.
  }
}

const sendMessage = async () => {
  stopFlag.value = false
  _loading.value = true

  if (index.value < 0) {
    _loading.value = false
    return
  }

  const currentRecord: ChatRecord = _currentChat.value.records[index.value]

  let error: boolean = false
  if (_currentChatId.value === undefined) {
    error = true
  }
  if (error) {
    _loading.value = false
    emits('error')
    return
  }

  progressStage.value = 'prepare'
  progressStatus.value = 'running'
  historyDurations.value = undefined
  currentRecord.stage_durations = undefined
  let receivedFinish = false
  let dataRequest: Promise<boolean> | undefined

  try {
    _currentChat.value.latest_record_time = new Date()
    _chatList.value.forEach((c: Chat) => {
      if (c.id === _currentChat.value.id) {
        c.latest_record_time = _currentChat.value.latest_record_time
      }
    })

    const controller: AbortController = new AbortController()
    activeController = controller
    const param = {
      question: currentRecord.question,
      chat_id: _currentChatId.value,
    }
    const response = await questionApi.add(param, controller)
    if (!response.ok || !response.body) {
      throw new Error(t('qa.query_progress.request_failed'))
    }
    const reader = response.body.getReader()
    const decoder = new TextDecoder('utf-8')

    let sql_answer = ''
    let chart_answer = ''

    let tempResult = ''

    while (true) {
      if (stopFlag.value) {
        controller.abort()
        break
      }

      const { done, value } = await reader.read()
      if (done) {
        break
      }

      let chunk = decoder.decode(value, { stream: true })
      tempResult += chunk
      const split = tempResult.match(/data:.*}\n\n/g)
      if (split) {
        chunk = split.join('')
        tempResult = tempResult.replace(chunk, '')
      } else {
        continue
      }
      if (chunk && chunk.startsWith('data:{')) {
        if (split) {
          for (const str of split) {
            let data
            try {
              data = JSONBig.parse(str.replace('data:{', '{'))
            } catch (err) {
              console.error('JSON string:', str)
              throw err
            }

            if (data.code && data.code !== 200) {
              ElMessage({
                message: data.msg,
                type: 'error',
                showClose: true,
              })
              _loading.value = false
              progressStatus.value = 'error'
              currentRecord.error = data.msg || t('qa.query_progress.request_failed')
              emits('error', currentRecord.id)
              controller.abort()
              return
            }

            switch (data.type) {
              case 'progress':
                if (['prepare', 'sql', 'query', 'chart'].includes(data.stage)) {
                  progressStage.value = data.stage
                }
                break
              case 'id':
                currentRecord.id = data.id
                _currentChat.value.records[index.value].id = data.id
                break
              case 'regenerate_record_id':
                currentRecord.regenerate_record_id = data.regenerate_record_id
                _currentChat.value.records[index.value].regenerate_record_id =
                  data.regenerate_record_id
                break
              case 'question':
                currentRecord.question = data.question
                _currentChat.value.records[index.value].question = data.question
                break
              case 'info':
                console.info(data.msg)
                break
              case 'brief':
                _currentChat.value.brief = data.brief
                _chatList.value.forEach((c: Chat) => {
                  if (c.id === _currentChat.value.id) {
                    c.brief = _currentChat.value.brief
                  }
                })
                break
              case 'error':
                currentRecord.error = data.content
                progressStatus.value = 'error'
                emits('error', currentRecord.id)
                return
              case 'sql-result':
                sql_answer += data.reasoning_content
                _currentChat.value.records[index.value].sql_answer = sql_answer
                break
              case 'sql':
                _currentChat.value.records[index.value].sql = data.content
                break
              case 'sql-data':
                dataRequest = getChatData(_currentChat.value.records[index.value].id)
                break
              case 'chart-result':
                chart_answer += data.reasoning_content
                _currentChat.value.records[index.value].chart_answer = chart_answer
                break
              case 'chart':
                _currentChat.value.records[index.value].chart = data.content
                break
              case 'datasource':
                if (!_currentChat.value.datasource) {
                  _currentChat.value.datasource = data.id
                }
                break
              case 'finish':
                receivedFinish = true
                break
            }
            await nextTick()
          }
        }
      }
    }
    if (stopFlag.value) return
    if (!receivedFinish) throw new Error(t('qa.query_progress.interrupted'))
    if (dataRequest && !(await dataRequest)) {
      throw new Error(t('qa.query_progress.result_failed'))
    }
    if (stopFlag.value) return
    progressStatus.value = 'complete'
    // Wait for stream EOF so the backend has finalized its record and logs.
    emits('finish', currentRecord.id)
  } catch (error) {
    if (stopFlag.value) return
    progressStatus.value = 'error'
    if (!currentRecord.error) {
      currentRecord.error = ''
    }
    if (currentRecord.error.trim().length !== 0) {
      currentRecord.error = currentRecord.error + '\n'
    }
    currentRecord.error = currentRecord.error + 'Error:' + error
    console.error('Error:', error)
    emits('error', currentRecord.id)
  } finally {
    activeController?.abort()
    activeController = undefined
    _loading.value = false
  }
}

const loadingData = ref(false)

function getChatData(recordId?: number) {
  loadingData.value = true
  return chatApi
    .get_chart_data(recordId)
    .then((response) => {
      _currentChat.value.records.forEach((record) => {
        if (record.id === recordId) {
          record.data = response
        }
      })
      return true
    })
    .catch(() => false)
    .finally(() => {
      loadingData.value = false
      emits('scrollBottom')
    })
}

function stop() {
  if (progressStatus.value !== 'running') return
  stopFlag.value = true
  progressStatus.value = 'stopped'
  activeController?.abort()
  _loading.value = false
  emits('stop')
}

const enableThousandsSeparatorList = ref<Array<string>>([])
const showLabel = ref<boolean>(false)

onBeforeUnmount(() => {
  stop()
})

onMounted(() => {
  if (props.message?.record?.id && !props.message.isTyping) {
    if (props.message.record.error) progressStatus.value = 'error'
    else if (props.message.record.finish) progressStatus.value = 'complete'
    if (progressStatus.value !== 'idle') loadHistoryTimings()
  }
  if (props.message?.record?.id && props.message?.record?.finish && !props.message?.record?.error) {
    getChatData(props.message.record.id)
  }
})

defineExpose({ sendMessage, index: () => index.value, stop })
</script>

<template>
  <BaseAnswer v-if="message" :message="message" :reasoning-name="reasoningName" :loading="_loading">
    <QueryProgress
      :stage="progressStage"
      :status="progressStatus"
      :durations="message.record?.stage_durations ?? historyDurations"
    />
    <ChartBlock
      v-if="!message.record?.error"
      v-model:show-label="showLabel"
      v-model:thousands-separator-list="enableThousandsSeparatorList"
      style="margin-top: 6px"
      :message="message"
      :record-id="recordId"
      :loading-data="loadingData"
    />
    <slot></slot>
    <template #tool>
      <slot name="tool"></slot>
    </template>
    <template #footer>
      <slot name="footer"></slot>
    </template>
  </BaseAnswer>
</template>

<style scoped lang="less"></style>
