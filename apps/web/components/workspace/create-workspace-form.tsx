/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { Dispatch, SetStateAction } from "react";
import { useEffect, useState } from "react";
import { observer } from "mobx-react";
import { Controller, useForm } from "react-hook-form";
import { Field } from "@makeplane/propel/components/field";
import { Input, InputGroup } from "@makeplane/propel/components/input";
import { ORGANIZATION_SIZE, RESTRICTED_URLS } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { Button } from "@makeplane/propel/components/button";
import { setToast } from "@plane/blocks/toast";
import type { IWorkspace } from "@plane/types";
// ui
import { Select } from "@plane/blocks/select";
import { validateWorkspaceName, validateSlug } from "@plane/utils";
// hooks
import { slugify } from "@/lib/slugify";
// hooks
import { useWorkspace } from "@/hooks/store/use-workspace";
import { useAppRouter } from "@/hooks/use-app-router";
// services
import { WorkspaceService } from "@/services/workspace.service";

type Props = {
  onSubmit?: (res: IWorkspace) => Promise<void>;
  defaultValues: {
    name: string;
    slug: string;
    organization_size: string;
  };
  setDefaultValues: Dispatch<SetStateAction<Pick<IWorkspace, "name" | "slug" | "organization_size">>>;
  secondaryButton?: React.ReactNode;
  primaryButtonText?: {
    loading: string;
    default: string;
  };
};

const workspaceService = new WorkspaceService();

/** 执行平台租户绑定（2026-12-04 定案：创建时填写租户ID+应用凭据）。
 * 返回 i18n key：成功 null；失败按错误码给人话（12-06 探真上线——错凭据
 * 当场说清原因，不再笼统「绑定失败」）。 */
const bindPlatform = async (
  workspaceSlug: string,
  tenantId: string,
  token: string,
  applicationId: string
): Promise<string | null> => {
  const response = await fetch(`/api/workspaces/${workspaceSlug}/orchestration/binding/`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tenantId, token, applicationId }),
  });
  if (response.ok) return null;
  const code = await response
    .clone()
    .json()
    .then((d: { code?: string }) => d?.code)
    .catch(() => undefined);
  if (code === "binding_credentials_rejected") return "orchestration_platform.credential_rejected";
  if (code === "binding_probe_unreachable") return "orchestration_platform.platform_unreachable";
  return "orchestration_platform.bind_failed";
};

export const CreateWorkspaceForm = observer(function CreateWorkspaceForm(props: Props) {
  const { t } = useTranslation();
  const {
    onSubmit,
    defaultValues,
    setDefaultValues,
    secondaryButton,
    primaryButtonText = {
      loading: "workspace_creation.button.loading",
      default: "workspace_creation.button.default",
    },
  } = props;
  // states
  const [slugError, setSlugError] = useState(false);
  const [invalidSlug, setInvalidSlug] = useState(false);
  // router
  const router = useAppRouter();
  // store hooks
  const { createWorkspace } = useWorkspace();
  // form info
  const {
    handleSubmit,
    control,
    setValue,
    getValues,
    formState: { errors, isSubmitting, isValid },
  } = useForm<IWorkspace & { tenantId?: string; platformToken?: string; applicationId?: string }>({
    defaultValues,
    mode: "onChange",
  });

  const handleCreateWorkspace = async (
    formData: IWorkspace & { tenantId?: string; platformToken?: string; applicationId?: string }
  ) => {
    // 租户 ID 与应用凭据必填（2026-12-04 定案；Enter 直提的兜底——正常路径按钮已禁用）
    if (!formData.tenantId?.trim() || !formData.platformToken?.trim()) {
      setToast({
        type: "error",
        title: t("workspace_creation.toast.error.title"),
        message: t("orchestration_platform.required"),
      });
      return;
    }
    try {
      const res = (await workspaceService.workspaceSlugCheck(formData.slug)) as { status: boolean };
      if (res.status === true && !RESTRICTED_URLS.includes(formData.slug)) {
        setSlugError(false);
        try {
          const workspaceResponse = await createWorkspace(formData);
          // 绑定租户（创建时机的唯一一次；失败不回滚工作区，toast 按错误码指引）
          const bindError = await bindPlatform(
            workspaceResponse.slug,
            formData.tenantId.trim(),
            formData.platformToken.trim(),
            formData.applicationId?.trim() ?? ""
          );
          if (bindError) {
            setToast({
              type: "error",
              title: t("workspace_creation.toast.error.title"),
              message: t(bindError),
            });
          }
          setToast({
            type: "success",
            title: t("workspace_creation.toast.success.title"),
            message: t("workspace_creation.toast.success.message"),
          });

          if (onSubmit) await onSubmit(workspaceResponse);
        } catch {
          setToast({
            type: "error",
            title: t("workspace_creation.toast.error.title"),
            message: t("workspace_creation.toast.error.message"),
          });
        }
      } else {
        setSlugError(true);
      }
    } catch {
      setToast({
        type: "error",
        title: t("workspace_creation.toast.error.title"),
        message: t("workspace_creation.toast.error.message"),
      });
    }
  };

  useEffect(
    () => () => {
      // when the component unmounts set the default values to whatever user typed in
      setDefaultValues(getValues());
    },
    [getValues, setDefaultValues]
  );

  return (
    <form
      className="space-y-6 sm:space-y-9"
      onSubmit={(e) => {
        void handleSubmit(handleCreateWorkspace)(e);
      }}
    >
      <div className="space-y-6 sm:space-y-7">
        <div className="flex flex-col gap-2 text-body-xs-regular">
          <label htmlFor="workspaceName">
            {t("workspace_creation.form.name.label")}
            <span className="ml-0.5 text-danger-primary">*</span>
          </label>
          <div className="flex flex-col gap-1">
            <Controller
              control={control}
              name="name"
              rules={{
                required: t("common.errors.required"),
                validate: (value) => validateWorkspaceName(value, true),
                maxLength: {
                  value: 80,
                  message: t("workspace_creation.errors.validation.name_length"),
                },
              }}
              render={({ field: { value, ref, onChange } }) => (
                <Field name="workspaceName" invalid={Boolean(errors.name)}>
                  <InputGroup size="2xl">
                    <Input
                      size="2xl"
                      id="workspaceName"
                      type="text"
                      value={value}
                      onChange={(e) => {
                        onChange(e.target.value);
                        setValue("name", e.target.value);
                        /* slug 统一经 slugify（2026-12-02：中文名转无声调拼音，
                           纯拉丁维持小写+空白转连字符——此前中文原样透传必 400） */
                        setValue("slug", slugify(e.target.value), { shouldValidate: true });
                      }}
                      ref={ref}
                      placeholder={t("workspace_creation.form.name.placeholder")}
                    />
                  </InputGroup>
                </Field>
              )}
            />
            <span className="text-caption-sm-regular text-danger-primary">{errors?.name?.message}</span>
          </div>
        </div>
        <div className="flex flex-col gap-2 text-body-xs-regular">
          <label htmlFor="workspaceUrl">
            {t("workspace_creation.form.url.label")}
            <span className="ml-0.5 text-danger-primary">*</span>
          </label>
          <Controller
            control={control}
            name="slug"
            rules={{
              required: t("common.errors.required"),
              maxLength: {
                value: 48,
                message: t("workspace_creation.errors.validation.url_length"),
              },
            }}
            render={({ field: { onChange, value, ref } }) => (
              <Field name="workspaceUrl" invalid={invalidSlug || Boolean(errors.slug)}>
                <InputGroup size="2xl">
                  <span className="text-caption-md-regular whitespace-nowrap text-secondary">
                    {window && window.location.host}/
                  </span>
                  <Input
                    size="2xl"
                    id="workspaceUrl"
                    type="text"
                    value={slugify(value)}
                    onChange={(e) => {
                      const validation = validateSlug(e.target.value);
                      if (validation === true) setInvalidSlug(false);
                      else setInvalidSlug(true);
                      onChange(e.target.value.toLowerCase());
                    }}
                    ref={ref}
                    placeholder={t("workspace_creation.form.url.placeholder")}
                  />
                </InputGroup>
              </Field>
            )}
          />
          {slugError && (
            <p className="-mt-3 text-body-xs-regular text-danger-primary">
              {t("workspace_creation.errors.validation.url_already_taken")}
            </p>
          )}
          {invalidSlug && (
            <p className="text-body-xs-regular text-danger-primary">
              {t("workspace_creation.errors.validation.url_alphanumeric")}
            </p>
          )}
          {errors.slug && <span className="text-caption-sm-regular text-danger-primary">{errors.slug.message}</span>}
        </div>
        <div className="flex flex-col gap-2 text-body-xs-regular">
          <span>
            {t("workspace_creation.form.organization_size.label")}
            <span className="ml-0.5 text-danger-primary">*</span>
          </span>
          <div className="w-full">
            <Controller
              name="organization_size"
              control={control}
              rules={{ required: t("common.errors.required") }}
              render={({ field: { value, onChange } }) => (
                <Select<string>
                  value={ORGANIZATION_SIZE.find((item) => item === value) ?? null}
                  onChange={onChange}
                  getValues={() => ORGANIZATION_SIZE}
                  getOptionValue={(item) => item}
                  getOptionLabel={(item) => item}
                  showSearch={false}
                  pinSelected={false}
                  placeholder={t("workspace_creation.form.organization_size.placeholder")}
                >
                  <Select.Trigger<string> variant="select-md">
                    {(selected) => (
                      <span className="grow truncate text-left">
                        {selected[0] ?? t("workspace_creation.form.organization_size.placeholder")}
                      </span>
                    )}
                  </Select.Trigger>
                </Select>
              )}
            />
            {errors.organization_size && (
              <span className="text-body-xs-regular text-danger-primary">{errors.organization_size.message}</span>
            )}
          </div>
        </div>
        <div className="flex flex-col gap-2 text-body-xs-regular">
          <span>
            {t("orchestration_platform.tenant_id")}
            <span className="ml-0.5 text-danger-primary">*</span>
          </span>
          <div className="flex flex-col gap-1">
            <Controller
              control={control}
              name="tenantId"
              rules={{ required: t("orchestration_platform.required") }}
              render={({ field: { value, onChange, ref } }) => (
                <Field name="platformTenantId" invalid={Boolean(errors.tenantId)}>
                  <InputGroup size="2xl">
                    <Input
                      size="2xl"
                      id="platformTenantId"
                      type="text"
                      value={value ?? ""}
                      onChange={onChange}
                      ref={ref}
                      placeholder={t("orchestration_platform.tenant_id_placeholder")}
                      autoComplete="off"
                    />
                  </InputGroup>
                </Field>
              )}
            />
            <span className="text-caption-sm-regular text-danger-primary">{errors?.tenantId?.message}</span>
          </div>
        </div>
        <div className="flex flex-col gap-2 text-body-xs-regular">
          <span>
            {t("orchestration_platform.credential")}
            <span className="ml-0.5 text-danger-primary">*</span>
          </span>
          <div className="flex flex-col gap-1">
            <Controller
              control={control}
              name="platformToken"
              rules={{ required: t("orchestration_platform.required") }}
              render={({ field: { value, onChange, ref } }) => (
                <Field name="platformCredential" invalid={Boolean(errors.platformToken)}>
                  <InputGroup size="2xl">
                    <Input
                      size="2xl"
                      id="platformCredential"
                      type="password"
                      value={value ?? ""}
                      onChange={onChange}
                      ref={ref}
                      placeholder={t("orchestration_platform.credential_placeholder")}
                      autoComplete="off"
                    />
                  </InputGroup>
                </Field>
              )}
            />
            <span className="text-caption-sm-regular text-tertiary">{t("orchestration_platform.hint")}</span>
          </div>
        </div>
        <div className="flex flex-col gap-2 text-body-xs-regular">
          <span>
            {t("orchestration_platform.application_id")}
            <span className="ml-0.5 text-danger-primary">*</span>
          </span>
          <div className="flex flex-col gap-1">
            <Controller
              control={control}
              name="applicationId"
              rules={{ required: t("orchestration_platform.required") }}
              render={({ field: { value, onChange, ref } }) => (
                <Field name="platformApplicationId" invalid={Boolean(errors.applicationId)}>
                  <InputGroup size="2xl">
                    <Input
                      size="2xl"
                      id="platformApplicationId"
                      type="text"
                      value={value ?? ""}
                      onChange={onChange}
                      ref={ref}
                      placeholder={t("orchestration_platform.application_id_placeholder")}
                      autoComplete="off"
                    />
                  </InputGroup>
                </Field>
              )}
            />
            <span className="text-caption-sm-regular text-danger-primary">{errors?.applicationId?.message}</span>
          </div>
        </div>
      </div>
      <div className="flex items-center gap-4">
        {secondaryButton}
        <Button
          variant="primary"
          type="submit"
          size="lg"
          stretch="auto"
          label={isSubmitting ? t(primaryButtonText.loading) : t(primaryButtonText.default)}
          disabled={!isValid}
          loading={isSubmitting}
        />
        {!secondaryButton && (
          <Button
            variant="secondary"
            type="button"
            size="lg"
            stretch="auto"
            label={t("common.go_back")}
            onClick={() => router.back()}
          />
        )}
      </div>
    </form>
  );
});
