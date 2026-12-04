"use client"

import {
  forwardRef,
  memo,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from "react"

import { HeadphonesIcon, SparklesIcon, ThumbsDownIcon, ThumbsUpIcon } from "lucide-react"

import { ConversationMessageBubble } from "@/components/chat/conversation-message-bubble"
import { ConversationMessageRow } from "@/components/chat/conversation-message-row"
import {
  ConversationMessageScroller,
  ConversationMessageScrollerItem,
  type ConversationMessageScrollerHandle,
} from "@/components/chat/conversation-message-scroller"
import { ImMessageHTML } from "@/components/im-message-html"
import { useImageLightbox } from "@/components/image-lightbox"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { submitImMessageFeedback, type ImMessage, type MessageRating } from "@/lib/api/im"
import { renderIMMessageHTML } from "@/lib/im-message"
import { cn, formatDateTime } from "@/lib/utils"
import { useI18n } from "@/i18n/provider"

type SupportChatMessageListProps = {
  messages?: ImMessage[] | null
  assistantName?: string
  onNearBottomVisible?: () => void
  hasMoreOlder?: boolean
  loadingOlder?: boolean
  onLoadOlder?: () => Promise<void>
}

export type SupportChatMessageListHandle = {
  scrollToBottom: () => void
}

function getDayKey(value?: string) {
  if (!value) {
    return "unknown"
  }
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return value.slice(0, 10)
  }
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(
    date.getDate()
  ).padStart(2, "0")}`
}

function getTimelineLabel(
  value: string | undefined,
  t: (key: string, values?: Record<string, string | number>) => string
) {
  if (!value) {
    return t("supportChat.justNow")
  }
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return value
  }
  const currentDayKey = getDayKey(value)
  const todayDayKey = getDayKey(new Date().toISOString())
  const timeText = `${String(date.getHours()).padStart(2, "0")}:${String(
    date.getMinutes()
  ).padStart(2, "0")}`
  if (currentDayKey === todayDayKey) {
    return t("supportChat.todayAt", { time: timeText })
  }
  return `${currentDayKey} ${timeText}`
}

export const SupportChatMessageList = forwardRef<SupportChatMessageListHandle, SupportChatMessageListProps>(
  function SupportChatMessageList(
    {
      messages,
      assistantName,
      onNearBottomVisible,
      hasMoreOlder = false,
      loadingOlder = false,
      onLoadOlder,
    },
    ref
  ) {
    const t = useI18n()
    const scrollerRef = useRef<ConversationMessageScrollerHandle | null>(null)
    const shouldStickToBottomRef = useRef(true)
    const onNearBottomVisibleRef = useRef(onNearBottomVisible)
    const safeMessages = Array.isArray(messages) ? messages : []

    useEffect(() => {
      onNearBottomVisibleRef.current = onNearBottomVisible
    }, [onNearBottomVisible])

    const scrollToBottom = useCallback(() => {
      scrollerRef.current?.scrollToBottom()
    }, [])

    const handleImageSettled = useCallback(() => {
      if (shouldStickToBottomRef.current) {
        scrollToBottom()
        onNearBottomVisibleRef.current?.()
      }
    }, [scrollToBottom])

    useImperativeHandle(ref, () => ({
      scrollToBottom,
    }))

    const handleLoadOlder = useCallback(async () => {
      if (!onLoadOlder || loadingOlder || !hasMoreOlder) {
        return
      }
      await onLoadOlder()
    }, [hasMoreOlder, loadingOlder, onLoadOlder])

    return (
      <ConversationMessageScroller
        ref={scrollerRef}
        className="flex min-h-0 flex-1"
        viewportClassName="bg-transparent"
        contentClassName="gap-3 px-3 py-3 sm:gap-4 sm:px-4 sm:py-4"
        hasMoreOlder={hasMoreOlder}
        loadingOlder={loadingOlder}
        onLoadOlder={onLoadOlder}
        onNearBottomChange={(nearBottom) => {
          shouldStickToBottomRef.current = nearBottom
        }}
        onNearBottomVisible={onNearBottomVisible}
        topSlot={
          hasMoreOlder && onLoadOlder ? (
            <div className="flex justify-center py-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={loadingOlder}
                onClick={() => void handleLoadOlder()}
                className="h-7 rounded-full bg-background/90 text-xs text-muted-foreground shadow-sm hover:bg-background hover:text-sky-700 dark:hover:text-sky-400"
              >
                {loadingOlder ? t("supportChat.loadingOlder") : t("supportChat.loadOlder")}
              </Button>
            </div>
          ) : null
        }
      >
        {safeMessages.length === 0 ? (
          <div className="flex min-h-32 items-center justify-center px-3 py-6 text-center text-sm leading-6 text-muted-foreground">
            {t("supportChat.emptyPrompt")}
          </div>
        ) : null}

        {safeMessages.map((message, index) => {
          const previousMessage = index > 0 ? safeMessages[index - 1] : null
          const showTimeline =
            index === 0 ||
            getDayKey(previousMessage?.sentAt) !== getDayKey(message.sentAt)

          return (
            <ConversationMessageScrollerItem
              key={message.id}
              messageId={`${message.id}`}
            >
              <MessageItem
                message={message}
                assistantName={assistantName}
                showTimeline={showTimeline}
                onImageSettled={handleImageSettled}
                timelineLabel={getTimelineLabel(message.sentAt, t)}
              />
            </ConversationMessageScrollerItem>
          )
        })}
      </ConversationMessageScroller>
    )
  }
)

function MessageFeedback({
  message,
}: {
  message: ImMessage
}) {
  const t = useI18n()
  const [rating, setRating] = useState<MessageRating | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const submit = useCallback(
    async (next: MessageRating) => {
      if (submitting || rating) {
        return
      }
      setSubmitting(true)
      try {
        await submitImMessageFeedback({
          conversationId: message.conversationId,
          messageId: message.id,
          rating: next,
        })
        setRating(next)
      } catch {
        // 反馈是增强能力，失败只保留按钮可再次点击，不打断对话。
      } finally {
        setSubmitting(false)
      }
    },
    [message.conversationId, message.id, rating, submitting]
  )

  if (rating) {
    return (
      <span className="px-1 text-[11px] text-muted-foreground">
        {t("supportChat.feedbackSubmitted")}
      </span>
    )
  }

  return (
    <span className="flex items-center gap-1">
      <button
        type="button"
        disabled={submitting}
        aria-label={t("supportChat.feedbackLike")}
        title={t("supportChat.feedbackLike")}
        onClick={() => void submit("like")}
        className="rounded p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-emerald-600 disabled:opacity-50 sm:p-1"
      >
        <ThumbsUpIcon className="size-3.5" />
      </button>
      <button
        type="button"
        disabled={submitting}
        aria-label={t("supportChat.feedbackDislike")}
        title={t("supportChat.feedbackDislike")}
        onClick={() => void submit("dislike")}
        className="rounded p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-rose-600 disabled:opacity-50 sm:p-1"
      >
        <ThumbsDownIcon className="size-3.5" />
      </button>
    </span>
  )
}

type MessageItemProps = {
  message: ImMessage
  assistantName?: string
  showTimeline: boolean
  onImageSettled: () => void
  timelineLabel: string
}

function resolveDisplaySenderName(
  message: ImMessage,
  assistantName: string | undefined,
  t: (key: string, values?: Record<string, string | number>) => string
) {
  if (message.senderType === "customer") {
    return t("supportChat.customerSelf")
  }
  const rawName = message.senderName?.trim() || ""
  if (message.senderType === "ai") {
    if (rawName && rawName.toUpperCase() !== "AI") {
      return rawName
    }
    const cleanAssistant = assistantName?.trim()
    if (cleanAssistant) {
      return cleanAssistant
    }
    return t("supportChat.agentLabel")
  }
  return rawName || t("supportChat.agentLabel")
}

const MessageItem = memo(
  function MessageItem({
    message,
    assistantName,
    showTimeline,
    onImageSettled,
    timelineLabel,
  }: MessageItemProps) {
    const t = useI18n()
    const { open } = useImageLightbox()
    const isCustomer = message.senderType === "customer"
    const isAi = message.senderType === "ai"
    const isAgent = message.senderType === "agent"
    const senderName = resolveDisplaySenderName(message, assistantName, t)
    const avatarSrc =
      !isCustomer && message.senderAvatar?.trim() ? message.senderAvatar.trim() : undefined
    const htmlContent = renderIMMessageHTML(message)
    const fallbackName = senderName.slice(0, 1).toUpperCase()

    return (
      <div>
        {showTimeline ? (
          <div className="mb-3 flex items-center justify-center">
            <Badge
              variant="outline"
              className="border-border bg-background/85 text-[11px] font-medium text-muted-foreground shadow-sm"
            >
              {timelineLabel}
            </Badge>
          </div>
        ) : null}

        <ConversationMessageRow
          align={isCustomer ? "end" : "start"}
          avatar={
            !isCustomer ? (
              <Avatar className="size-7 shrink-0 sm:size-8">
                {avatarSrc ? <AvatarImage src={avatarSrc} alt={senderName} /> : null}
                <AvatarFallback
                  className={cn(
                    isAi
                      ? "bg-gradient-to-br from-primary via-primary to-primary/80 text-white shadow-xs ring-1 ring-black/10 dark:ring-white/20"
                      : isAgent
                        ? "bg-emerald-600/12 text-emerald-700 ring-1 ring-emerald-600/20 dark:bg-emerald-500/20 dark:text-emerald-300"
                        : "bg-primary/10 text-primary ring-1 ring-primary/15"
                  )}
                >
                  {isAi ? (
                    <SparklesIcon className="size-3.5 sm:size-4" aria-hidden="true" />
                  ) : isAgent ? (
                    <HeadphonesIcon className="size-3.5 sm:size-4" aria-hidden="true" />
                  ) : (
                    fallbackName || t("supportChat.customerFallback")
                  )}
                </AvatarFallback>
              </Avatar>
            ) : null
          }
          contentClassName="min-w-0 max-w-[88%] gap-1.5 sm:max-w-[86%]"
          headerClassName="flex-wrap gap-x-2 gap-y-1 px-1 text-[11px]"
          header={
            <>
              <span className="font-medium">{senderName}</span>
              <span>{formatDateTime(message.sentAt)}</span>
              {isCustomer ? (
                <span>{message.agentRead ? t("supportChat.agentRead") : t("supportChat.agentUnread")}</span>
              ) : null}
            </>
          }
          footer={
            message.senderType === "ai" ? (
              <MessageFeedback message={message} />
            ) : null
          }
        >
          <ConversationMessageBubble
            variant={isCustomer ? "customer" : "system"}
            className={cn(
              "rounded-lg border-0 px-3 py-2 text-sm leading-normal shadow-[0_10px_22px_rgba(15,23,42,0.06)]",
              isCustomer
                ? "!bg-[#a9ea7a] !text-[#161616] dark:!bg-emerald-500 dark:!text-emerald-950"
                : "!border-border !bg-card !text-card-foreground dark:!bg-background"
            )}
          >
            <ImMessageHTML
              html={htmlContent}
              className={cn(
                isCustomer
                  ? "[&_p]:text-[#161616] dark:[&_p]:text-emerald-950 [&_a]:text-[#161616] dark:[&_a]:text-emerald-950 [&_a]:underline [&_img]:cursor-zoom-in"
                  : "[&_a]:text-card-foreground [&_a]:underline [&_img]:cursor-zoom-in"
              )}
              onImageSettled={onImageSettled}
              onImageClick={open}
            />
          </ConversationMessageBubble>
        </ConversationMessageRow>
      </div>
    )
  },
  (prevProps, nextProps) =>
    isSameMessageItemRender(prevProps.message, nextProps.message) &&
    prevProps.assistantName === nextProps.assistantName &&
    prevProps.showTimeline === nextProps.showTimeline &&
    prevProps.timelineLabel === nextProps.timelineLabel &&
    prevProps.onImageSettled === nextProps.onImageSettled
)

function isSameMessageItemRender(prev: ImMessage, next: ImMessage) {
  return (
    prev.id === next.id &&
    prev.senderType === next.senderType &&
    prev.senderName === next.senderName &&
    prev.senderAvatar === next.senderAvatar &&
    prev.messageType === next.messageType &&
    prev.content === next.content &&
    prev.payload === next.payload &&
    prev.sentAt === next.sentAt &&
    prev.agentRead === next.agentRead
  )
}
