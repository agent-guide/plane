/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState, useRef, useEffect, useId } from "react";
import { combine } from "@atlaskit/pragmatic-drag-and-drop/combine";
import { autoScrollForElements } from "@atlaskit/pragmatic-drag-and-drop-auto-scroll/element";
import { observer } from "mobx-react";
import { useParams, usePathname } from "next/navigation";
// plane imports
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { Icon } from "@makeplane/propel/components/icon";
import { SearchOutline } from "@makeplane/propel/icons";
import { Input } from "@makeplane/propel/components/input";
import { ListItem, ListItemLabel } from "@makeplane/propel/components/list";
import { ListItemButton } from "@makeplane/propel/elements/list";
import { setToast } from "@plane/blocks/toast";
import { Loader } from "@plane/blocks/skeleton";
import { copyUrlToClipboard, cn, orderJoinedProjects } from "@plane/utils";
// components
import { CreateProjectModal } from "@/components/project/create-project-modal";
// hooks
import { useCommandPalette } from "@/hooks/store/use-command-palette";
import { useProject } from "@/hooks/store/use-project";
import { useUserPermissions } from "@/hooks/store/user";
// plane web imports
import type { TProject } from "@plane/types";
// components
import { SidebarSectionMenu } from "@/components/sidebar/sidebar-section-menu";
// local imports
import { SidebarProjectsListItem } from "./projects-list-item";

export const SidebarProjectsList = observer(function SidebarProjectsList() {
  // states
  const [isAllProjectsListOpen, setIsAllProjectsListOpen] = useState(true);
  const [isProjectModalOpen, setIsProjectModalOpen] = useState(false);
  const [isScrolled, setIsScrolled] = useState(false); // scroll animation state
  const [searchQuery, setSearchQuery] = useState("");
  const searchInputId = useId();
  // refs
  const containerRef = useRef<HTMLDivElement | null>(null);
  // store hooks
  const { t } = useTranslation();
  const { toggleCreateProjectModal } = useCommandPalette();
  const { allowPermissions } = useUserPermissions();
  const { loader, getPartialProjectById, joinedProjectIds: joinedProjects, updateProjectView } = useProject();
  // router params
  const { workspaceSlug } = useParams();
  const pathname = usePathname();

  // auth
  const isAuthorizedUser = allowPermissions(
    [EUserPermissions.ADMIN, EUserPermissions.MEMBER],
    EUserPermissionsLevel.WORKSPACE
  );

  // 全量展示，搜索只过滤当前已加载的 joined projects；名称与标识均可检索。
  const query = searchQuery.trim().toLowerCase();
  const displayedProjects = query
    ? joinedProjects.filter((projectId) => {
        const project = getPartialProjectById(projectId);
        if (!project) return false;
        return project.name.toLowerCase().includes(query) || project.identifier.toLowerCase().includes(query);
      })
    : joinedProjects;

  const handleCopyText = (projectId: string) => {
    copyUrlToClipboard(`${workspaceSlug}/projects/${projectId}/issues`).then(() => {
      setToast({
        type: "success",
        title: t("link_copied"),
        message: t("project_link_copied_to_clipboard"),
      });
      return null;
    });
  };

  const handleOnProjectDrop = (
    sourceId: string | undefined,
    destinationId: string | undefined,
    shouldDropAtEnd: boolean
  ) => {
    if (!sourceId || !destinationId || !workspaceSlug) return;
    if (sourceId === destinationId) return;

    const joinedProjectsList: TProject[] = [];
    joinedProjects.map((projectId) => {
      const projectDetails = getPartialProjectById(projectId);
      if (projectDetails) joinedProjectsList.push(projectDetails);
    });

    const sourceIndex = joinedProjects.indexOf(sourceId);
    const destinationIndex = shouldDropAtEnd ? joinedProjects.length : joinedProjects.indexOf(destinationId);

    if (joinedProjectsList.length <= 0) return;

    const updatedSortOrder = orderJoinedProjects(sourceIndex, destinationIndex, sourceId, joinedProjectsList);
    if (updatedSortOrder != undefined)
      updateProjectView(workspaceSlug.toString(), sourceId, { sort_order: updatedSortOrder }).catch(() => {
        setToast({
          type: "error",
          title: t("error"),
          message: t("something_went_wrong"),
        });
      });
  };

  /**
   * Implementing scroll animation styles based on the scroll length of the container
   */
  useEffect(() => {
    const handleScroll = () => {
      if (containerRef.current) {
        const scrollTop = containerRef.current.scrollTop;
        setIsScrolled(scrollTop > 0);
      }
    };
    const currentContainerRef = containerRef.current;
    if (currentContainerRef) {
      currentContainerRef.addEventListener("scroll", handleScroll);
    }
    return () => {
      if (currentContainerRef) {
        currentContainerRef.removeEventListener("scroll", handleScroll);
      }
    };
  }, [containerRef]);

  useEffect(() => {
    const element = containerRef.current;

    if (!element) return;

    return combine(
      autoScrollForElements({
        element,
        canScroll: ({ source }) => source?.data?.dragInstanceId === "PROJECTS",
        getAllowedAxis: () => "vertical",
      })
    );
  }, [containerRef]);

  const toggleListDisclosure = (isOpen: boolean) => {
    setIsAllProjectsListOpen(isOpen);
    localStorage.setItem("isAllProjectsListOpen", isOpen.toString());
  };
  useEffect(() => {
    if (pathname.includes("projects")) {
      setIsAllProjectsListOpen(true);
      localStorage.setItem("isAllProjectsListOpen", "true");
    }
  }, [pathname]);
  return (
    <>
      {workspaceSlug && (
        <CreateProjectModal
          isOpen={isProjectModalOpen}
          onClose={() => setIsProjectModalOpen(false)}
          setToFavorite={false}
          workspaceSlug={workspaceSlug.toString()}
        />
      )}
      <div
        ref={containerRef}
        className={cn({
          "sb-scrolled": isScrolled,
        })}
      >
        <>
          <SidebarSectionMenu
            title={t("projects")}
            listHref={`/${workspaceSlug}/projects/`}
            onAdd={isAuthorizedUser ? () => setIsProjectModalOpen(true) : undefined}
            addLabel={t("create_project")}
            dragInstanceId="PROJECTS"
            isOpen={isAllProjectsListOpen}
            onOpenChange={toggleListDisclosure}
            loading={
              loader === "init-loader" ? (
                <Loader className="w-full space-y-1.5">
                  {Array.from({ length: 4 }).map((_, index) => (
                    // oxlint-disable-next-line react/no-array-index-key
                    <Loader.Item key={index} height="28px" />
                  ))}
                </Loader>
              ) : null
            }
          >
            <div className="sticky top-0 z-10 mb-1.5 bg-surface-2 px-2.5 py-1">
              <label
                htmlFor={searchInputId}
                className="flex h-9 items-center gap-2 rounded-lg px-2.5 text-tertiary transition-colors focus-within:bg-layer-transparent-selected focus-within:ring-1 focus-within:ring-accent-strong/20 hover:bg-layer-transparent-hover"
              >
                <Icon icon={SearchOutline} tint="placeholder" />
                <Input
                  id={searchInputId}
                  size="md"
                  type="text"
                  value={searchQuery}
                  onChange={(event) => setSearchQuery(event.target.value)}
                  placeholder={t("search")}
                  aria-label={t("search")}
                />
              </label>
            </div>
            {displayedProjects.map((projectId, index) => (
              <SidebarProjectsListItem
                key={projectId}
                projectId={projectId}
                handleCopyText={() => handleCopyText(projectId)}
                projectListType={"JOINED"}
                disableDrag={false}
                disableDrop={false}
                isLastChild={index === displayedProjects.length - 1}
                handleOnProjectDrop={handleOnProjectDrop}
              />
            ))}
            {query && displayedProjects.length === 0 ? (
              <div className="px-2.5 py-2 text-12 text-tertiary">{t("no_matching_results")}</div>
            ) : null}
          </SidebarSectionMenu>
        </>

        {isAuthorizedUser && joinedProjects?.length === 0 && (
          <ListItem density="comfortable">
            <ListItemButton
              type="button"
              onClick={() => {
                toggleCreateProjectModal(true);
              }}
            >
              <ListItemLabel>{t("add_project")}</ListItemLabel>
            </ListItemButton>
          </ListItem>
        )}
      </div>
    </>
  );
});
