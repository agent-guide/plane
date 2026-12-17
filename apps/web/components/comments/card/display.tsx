/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { ReactNode } from "react";
import { useCallback, useEffect, useState } from "react";
import { observer } from "mobx-react";
import { usePathname } from "next/navigation";
// plane imports
import { Avatar } from "@makeplane/propel/components/avatar";
import { ActivityCommentCard, ActivityCommentHeader, ActivityTimelineTimestamp } from "@plane/blocks/activity";
import type { EditorRefApi } from "@plane/editor";
import { useHashScroll } from "@plane/hooks";
import { GlobeOutline, LockOutline } from "@makeplane/propel/icons";
import { EIssueCommentAccessSpecifier } from "@plane/types";
import type { TCommentsOperations, TIssueComment } from "@plane/types";
import { calculateTimeAgo, getFileURL, renderFormattedDate, renderFormattedTime } from "@plane/utils";
// components
import { LiteTextEditor } from "@/components/editor/lite-text";
// local imports
import { CommentReactions } from "../comment-reaction";
import { CommentCardEditForm } from "./edit-form";
import { EmojiReactionButton, EmojiReactionPicker } from "@plane/blocks/emoji-reaction";
import { useMember } from "@/hooks/store/use-member";
import { ChatBubble } from "@/core/components/agent-teams/chat/chat-bubble";
import { ContextFileList } from "@/core/components/agent-teams/context-file-list";

export type TCommentCardDisplayProps = {
  activityOperations: TCommentsOperations;
  comment: TIssueComment;
  disabled: boolean;
  entityId: string;
  projectId?: string;
  readOnlyEditorRef: React.RefObject<EditorRefApi | null>;
  showAccessSpecifier: boolean;
  workspaceId: string;
  workspaceSlug: string;
  isEditing?: boolean;
  setIsEditing?: (isEditing: boolean) => void;
  renderFooter?: (ReactionsComponent: ReactNode | null) => ReactNode;
  renderQuickActions?: () => ReactNode;
  /** Draw the timeline rail down to the next entry. */
  showConnector?: boolean;
  /** 气泡态（12-07 消息流合流）：评论作为消息流里的人消息气泡（右对齐、
      sage 底），复用同一套编辑/表情/快捷操作/回复能力，仅换外壳。 */
  variant?: "card" | "bubble";
  /** 当前登录用户 id：气泡态下仅「自己的评论」右对齐，他人/bot 均左。 */
  currentUserId?: string;
};

export const CommentCardDisplay = observer(function CommentCardDisplay(props: TCommentCardDisplayProps) {
  const {
    activityOperations,
    comment,
    disabled,
    projectId,
    readOnlyEditorRef,
    showAccessSpecifier,
    workspaceId,
    workspaceSlug,
    isEditing = false,
    setIsEditing,
    renderFooter,
    renderQuickActions,
    showConnector = true,
    variant = "card",
    currentUserId,
  } = props;
  // states
  const [isHighlighted, setIsHighlighted] = useState(false);
  // state
  const [isPickerOpen, setIsPickerOpen] = useState(false);
  // store hooks
  const { getUserDetails } = useMember();
  // derived values
  const userDetails = getUserDetails(comment?.actor);
  const displayName = comment?.actor_detail?.is_bot
    ? comment?.actor_detail?.first_name + `Bot`
    : (userDetails?.display_name ?? comment?.actor_detail?.display_name);
  const avatarUrl = userDetails?.avatar_url ?? comment?.actor_detail?.avatar_url;

  const userReactions = activityOperations.userReactions(comment.id);

  // navigation
  const pathname = usePathname();
  // derived values
  const commentBlockId = `comment-${comment?.id}`;
  // Check if there are any reactions to determine if we should render the footer
  const reactionIds = activityOperations.reactionIds(comment.id);
  const hasReactions = reactionIds && Object.keys(reactionIds).some((key) => reactionIds[key]?.length > 0);

  // scroll to comment
  const { isHashMatch } = useHashScroll({
    elementId: commentBlockId,
    pathname,
  });

  useEffect(() => {
    if (!isHashMatch) return;
    setIsHighlighted(true);
    const timeout = setTimeout(() => {
      setIsHighlighted(false);
    }, 8000);

    return () => clearTimeout(timeout);
  }, [isHashMatch]);

  const handleEmojiSelect = useCallback(
    (emoji: string) => {
      if (!userReactions) return;
      // emoji is already in decimal string format from EmojiReactionPicker
      void activityOperations.react(comment.id, emoji, userReactions);
    },
    [activityOperations, comment.id, userReactions]
  );

  const shouldRenderReactions = hasReactions && !disabled;

  const reactions = shouldRenderReactions ? (
    <CommentReactions comment={comment} disabled={disabled} activityOperations={activityOperations} />
  ) : null;

  const footer = !isEditing && reactions ? (renderFooter ? renderFooter(reactions) : reactions) : undefined;

  const body = (
    <div id={commentBlockId}>
      {isEditing && setIsEditing ? (
        <CommentCardEditForm
          activityOperations={activityOperations}
          comment={comment}
          isEditing={isEditing}
          readOnlyEditorRef={readOnlyEditorRef.current}
          setIsEditing={setIsEditing}
          projectId={projectId}
          workspaceId={workspaceId}
          workspaceSlug={workspaceSlug}
        />
      ) : (
        <LiteTextEditor
          editable={false}
          ref={readOnlyEditorRef}
          id={comment.id}
          initialValue={comment.comment_html ?? ""}
          workspaceId={workspaceId}
          workspaceSlug={workspaceSlug}
          containerClassName="p-0!"
          projectId={projectId?.toString()}
          displayConfig={{
            fontSize: "small-font",
          }}
          parentClassName="border-none"
        />
      )}
      {!isEditing ? (
        <ContextFileList
          files={(comment.attachment_details ?? []).map((attachment) => ({
            id: attachment.id,
            name: attachment.attributes.name,
            size: attachment.attributes.size,
            url: attachment.asset_url,
          }))}
        />
      ) : null}
    </div>
  );

  const visibilityIcon = showAccessSpecifier ? (
    comment.access === EIssueCommentAccessSpecifier.INTERNAL ? (
      <LockOutline className="size-3" />
    ) : (
      <GlobeOutline className="size-3" />
    )
  ) : undefined;

  // 气泡态：评论 = 消息流里的消息气泡，复用同一套编辑/表情/快捷操作/回复
  // 能力，仅换外壳——不重复实现评论 CRUD。分侧：仅「自己的评论」右对齐，
  // 他人/bot 均左（agent 底）——「黑白灰=人、sage=agent」品牌语法里，
  // 右=我、左=非我，与会话侧/agent 气泡同族。
  const isMine = !!currentUserId && comment.actor === currentUserId;
  if (variant === "bubble") {
    return (
      <div className={`mt-3 ${isMine ? "max-w-[72%] self-end" : "max-w-[min(85%,72ch)] self-start"}`}>
        <ChatBubble side={isMine ? "user" : "agent"}>
          <div className="mb-0.5 flex items-center gap-1.5 text-caption-sm-regular text-tertiary">
            <span className="font-semibold text-secondary">{displayName}</span>
            <ActivityTimelineTimestamp
              tooltip={`${renderFormattedDate(comment.created_at)} at ${renderFormattedTime(comment.created_at)}`}
            >
              {renderFormattedTime(comment.created_at)}
              {comment.edited_at && " (edited)"}
            </ActivityTimelineTimestamp>
            {visibilityIcon}
            {!disabled && (
              <span className="ml-auto flex items-center gap-1">
                <EmojiReactionPicker
                  isOpen={isPickerOpen}
                  handleToggle={setIsPickerOpen}
                  onChange={handleEmojiSelect}
                  disabled={disabled}
                  render={<EmojiReactionButton />}
                  placement="bottom-start"
                />
                {renderQuickActions ? renderQuickActions() : null}
              </span>
            )}
          </div>
          {body}
          {footer}
        </ChatBubble>
      </div>
    );
  }

  return (
    <ActivityCommentCard
      id={comment.id}
      showConnector={showConnector}
      highlighted={isHighlighted}
      avatar={
        <Avatar alt={displayName} fallback={displayName?.[0]?.toUpperCase()} size="2xs" src={getFileURL(avatarUrl)} />
      }
      header={
        <ActivityCommentHeader
          author={displayName}
          action="commented"
          visibilityIcon={visibilityIcon}
          timestamp={
            <ActivityTimelineTimestamp
              tooltip={`${renderFormattedDate(comment.created_at)} at ${renderFormattedTime(comment.created_at)}`}
            >
              {calculateTimeAgo(comment.created_at)}
              {comment.edited_at && " (edited)"}
            </ActivityTimelineTimestamp>
          }
          actions={
            !disabled ? (
              <>
                <EmojiReactionPicker
                  isOpen={isPickerOpen}
                  handleToggle={setIsPickerOpen}
                  onChange={handleEmojiSelect}
                  disabled={disabled}
                  render={<EmojiReactionButton />}
                  placement="bottom-start"
                />
                {renderQuickActions ? renderQuickActions() : null}
              </>
            ) : undefined
          }
        />
      }
      footer={footer}
    >
      {body}
    </ActivityCommentCard>
  );
});
