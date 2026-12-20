<template>
  <div :style="{ '--sidebar-w': sidebarWidth + 'px', '--top-banner': showTopBanner ? bannerHeight : '0px' }">
    <!-- Fixed global onboarding banner shown above everything.
         Desktop-only: on mobile it clutters the top and steals height from
         full-height views (the report chat prompt box gets clipped). -->
    <div v-if="showGlobalOnboardingBanner" class="hidden sm:block fixed top-0 start-0 end-0 z-[1000]">
      <div
        @click="router.push(showGlobalOnboardingBannerLink)"
        class="text-center cursor-pointer text-white text-sm bg-blue-600/95 dark:bg-blue-700/90 hover:bg-blue-700/90 dark:hover:bg-blue-600/90 py-2 flex items-center justify-center shadow-md"
      >
        <UIcon name="i-heroicons-rocket-launch" class="h-5 me-2" />
        <span>{{ showGlobalOnboardingBannerText }}</span>
      </div>
    </div>

    <!-- License expiry countdown banner (shown in the last 30 days, and after expiry) -->
    <div v-if="showLicenseBanner" class="hidden sm:block fixed top-0 start-0 end-0 z-[1000]">
      <div
        :class="[
          'text-center text-sm py-2 px-4 flex items-center justify-center gap-2 shadow-md',
          licenseExpired
            ? 'bg-red-600/95 text-white'
            : 'bg-amber-500/95 text-white',
          canModifySettings ? 'cursor-pointer hover:opacity-95' : ''
        ]"
        @click="canModifySettings ? router.push('/settings/license') : null"
      >
        <UIcon :name="licenseExpired ? 'i-heroicons-exclamation-circle' : 'i-heroicons-exclamation-triangle'" class="h-5 shrink-0" />
        <span>{{ licenseBannerText }}</span>
        <span v-if="canModifySettings" class="underline underline-offset-2 font-medium ms-1">
          {{ $t('settings.licensePage.banner.viewLicense') }}
        </span>
      </div>
    </div>
    <!-- A scheduled task shared with me, not answered yet: stays on every page
         until I turn it on or say Not now (desktop; phones see it on home). -->
    <div v-if="showInviteBanner" class="hidden sm:block fixed top-0 start-0 end-0 z-[1000]">
      <SharedTaskInvites variant="bar" />
    </div>
  <!-- Mobile top bar: the sidebar is off-canvas on phones, so this gives a
       hamburger to open it plus quick access to New Report. Hidden on sm+ and
       on the immersive report-detail page (which has its own header). -->
  <div v-if="!isExcel && showMobileBar"
    :class="[
      'sm:hidden fixed start-0 end-0 z-40 h-12 flex items-center justify-between px-3 bg-gray-50 dark:bg-gray-950 border-b border-gray-200/80 dark:border-gray-800',
      'top-0'
    ]">
    <button @click="openMobile" class="flex items-center justify-center w-9 h-9 -ms-1 rounded-md text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800/70" aria-label="Open menu">
      <UIcon name="i-heroicons-bars-3" class="w-6 h-6" />
    </button>
    <button @click="router.push('/')" class="flex items-center gap-2 min-w-0">
      <img :src="workspaceIconUrl || '/assets/logo-128.png'" alt="BOW" class="max-h-6 max-w-[84px] object-contain" />
    </button>
    <button @click="createNewReport" class="flex items-center justify-center w-9 h-9 -me-1 rounded-md text-blue-500 hover:bg-gray-100 dark:hover:bg-gray-800/70" aria-label="New report">
      <UIcon name="heroicons-plus-circle" class="w-6 h-6" />
    </button>
  </div>

  <!-- Backdrop behind the mobile drawer -->
  <div v-if="mobileOpen" class="sm:hidden fixed inset-0 z-40 bg-black/40" @click="closeMobile" />

  <aside id="separator-sidebar"
    ref="sidebarEl"
    :class="[
      'fixed start-0 z-50 sm:z-40 bg-gray-50 dark:bg-gray-950 transition-transform duration-300 sm:translate-x-0 sm:rtl:translate-x-0 border-e border-gray-200/80 dark:border-gray-800',
      isResizingSidebar ? '' : 'sm:transition-all',
      mobileOpen ? 'translate-x-0 rtl:translate-x-0' : '-translate-x-full rtl:translate-x-full',
      isCollapsed ? 'sm:w-14' : 'sidebar-resizable',
      mobileOpen ? 'w-72' : 'w-60',
      showTopBanner ? 'top-0 sm:top-10 bottom-0' : 'top-0 bottom-0'
    ]"
    aria-label="Sidebar">
    <!-- Drag-to-resize handle, on the sidebar's inner (border-e) edge. Logical
         `end-0` puts it on the right in LTR and the left in RTL automatically;
         the drag math flips with the locale in onHandlePointerDown. Desktop and
         expanded only — collapsed is a fixed icon rail, mobile is a drawer. -->
    <div
      v-if="!isCollapsed && !mobileOpen"
      class="sidebar-resize-handle no-press hidden sm:block absolute top-0 end-0 h-full w-1.5 -me-0.5 z-50 cursor-col-resize group"
      role="separator"
      aria-orientation="vertical"
      tabindex="0"
      :aria-label="$t('nav.resizeSidebar')"
      :aria-valuenow="sidebarWidth"
      :aria-valuemin="SIDEBAR_MIN_WIDTH"
      :aria-valuemax="SIDEBAR_MAX_WIDTH"
      @pointerdown="onHandlePointerDown"
      @keydown="onHandleKeydown"
      @dblclick="resetSidebarWidth"
    >
      <span
        class="absolute top-0 end-0 h-full w-px bg-transparent group-hover:bg-blue-400/70 dark:group-hover:bg-blue-500/70 group-focus-visible:bg-blue-500 transition-colors"
        :class="isResizingSidebar ? '!bg-blue-500' : ''"
      ></span>
    </div>
    <button v-if="isCollapsed" @click="toggleSidebar"
          class="flex items-center justify-center w-full px-2 py-2 -mb-4 rounded-lg bg-gray-50 dark:bg-gray-950 text-gray-700 dark:text-gray-300 hover:text-blue-500 transition-colors">
            <UTooltip :text="$t('nav.expandSidebar')" :popper="{ placement: tooltipPlacement }">
              <span class="flex items-center justify-center w-4 h-4 text-sm">
                <SidebarIcon class="w-4 h-4 rtl-flip" />
              </span>
            </UTooltip>
          </button>
    <div class="sidebar-scroll h-full px-3 py-4 bg-gray-50 dark:bg-gray-950 flex flex-col" :class="isShortSidebar ? 'overflow-y-auto' : ''">

      <ul class="font-normal text-sm !ps-0 shrink-0">
        <li class="flex items-center mb-3" :class="isCollapsed ? 'flex-col gap-1' : 'justify-between'">
            <!-- Workspace header. With a single org this is just a link home
                 (the only desktop path to '/'). With several, it doubles as the
                 org switcher and carries 'Home' as its first item so that path
                 isn't lost. Users with one org see no switcher affordance,
                 unless they may create another organization: the menu is
                 where "Create organization" lives. -->
            <UDropdown v-if="showOrganizationMenu" :items="organizationDropdownItems"
              :popper="{ placement: isCollapsed ? 'right-start' : 'bottom-start' }" class="min-w-0"
              :ui="{ width: 'w-56', item: { size: 'text-sm', padding: 'px-2 py-1.5' } }">
              <template #item="{ item }">
                <img v-if="item.iconUrl" :src="item.iconUrl" alt="" class="w-4 h-4 shrink-0 rounded object-contain" />
                <UIcon v-else-if="item.icon" :name="item.icon" class="w-4 h-4 shrink-0 text-ink-muted" />
                <span v-else class="w-4 h-4 shrink-0"></span>
                <span class="truncate text-gray-700 dark:text-gray-200" :data-testid="item.testId || undefined">{{ item.label }}</span>
                <UIcon v-if="item.isCurrent" name="i-heroicons-check" class="w-4 h-4 shrink-0 ms-auto text-ink-muted" />
              </template>
              <button :class="workspaceButtonClass" :aria-label="$t('nav.switchOrganization')">
                <img :src="workspaceIconUrl || '/assets/logo-128.png'" :alt="logoAlt" :title="hideOrgName ? organization?.name : undefined" :class="isCollapsed ? 'w-8 object-contain' : workspaceLogoClass" />
                <span v-if="showText && organization?.name && !hideOrgName" class="text-sm font-semibold text-gray-700 dark:text-gray-200 truncate">{{ organization.name }}</span>
                <UIcon v-if="showText" name="i-heroicons-chevron-up-down" class="w-3.5 h-3.5 shrink-0 text-ink-muted" />
              </button>
            </UDropdown>
            <button v-else @click="router.push('/')" :class="workspaceButtonClass">
              <img :src="workspaceIconUrl || '/assets/logo-128.png'" :alt="logoAlt" :title="hideOrgName ? organization?.name : undefined" :class="isCollapsed ? 'w-8 object-contain' : workspaceLogoClass" />
              <span v-if="showText && organization?.name && !hideOrgName" class="text-sm font-semibold text-gray-700 dark:text-gray-200 truncate">{{ organization.name }}</span>
            </button>
            <div class="flex items-center gap-0.5" :class="isCollapsed ? 'flex-col' : ''">
              <!-- Search (opens the ⌘K command palette) -->
              <UTooltip :text="$t('commandPalette.placeholder')" :popper="{ placement: tooltipPlacement }">
                <button
                  @click="openCommandPalette"
                  class="flex items-center justify-center w-7 h-7 rounded-md text-ink-muted hover:text-gray-700 dark:text-gray-500 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800/70 transition-colors"
                  aria-label="Search"
                >
                  <UIcon name="i-heroicons-magnifying-glass" class="w-[18px] h-[18px]" />
                </button>
              </UTooltip>
              <!-- Collapse sidebar (expanded state only; collapsed uses the top expand button) -->
              <UTooltip v-if="!isCollapsed && !mobileOpen" :text="$t('nav.collapseSidebar')" :popper="{ placement: tooltipPlacement }">
                <button
                  @click="toggleSidebar"
                  class="flex items-center justify-center w-7 h-7 rounded-md text-ink-muted hover:text-gray-700 dark:text-gray-500 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800/70 transition-colors"
                  aria-label="Collapse sidebar"
                >
                  <SidebarIcon class="w-[18px] h-[18px] rtl-flip" />
                </button>
              </UTooltip>
            </div>
        </li>
        <!-- The organization's tagline (Settings → Branding), under its logo.
             Only in the expanded sidebar: the collapsed rail has no room for
             a line of text. Absent unless one is set. -->
        <li v-if="brandTagline && showText" class="-mt-1.5 mb-3 px-1" data-testid="sidebar-tagline">
          <p v-text-dir class="truncate text-2xs font-medium uppercase tracking-widest text-blue-600 dark:text-blue-400" :title="brandTagline">{{ brandTagline }}</p>
        </li>

      </ul>

      <!-- Main nav ⇄ admin console. Inside /settings the app nav slides away
           and the admin nav takes its place (and back on "Back to app"). Both
           panes share this wrapper so the footer below never moves. Route-
           driven: a refresh or deep link lands straight in the right pane,
           with no animation on first paint. -->
      <div :class="['relative flex flex-col', isShortSidebar ? 'shrink-0' : 'flex-1 min-h-0']">
        <Transition :name="adminNavTransition">
        <AdminSidebarNav
          v-if="isAdminMode"
          key="admin"
          :collapsed="isCollapsed"
          :show-text="showText"
          :tooltip-placement="tooltipPlacement"
          :animate="sidebarSwapReady"
        />
        <div v-else key="main" :class="['flex flex-col', isShortSidebar ? 'shrink-0' : 'flex-1 min-h-0']">
      <ul class="font-normal text-sm !ps-0 shrink-0">
        <li>
             <button
               name="create-report"
               @click="createNewReport"
               :class="[
                 'flex items-center px-2.5 py-1.5 w-full rounded-md text-blue-500 hover:bg-gray-100 dark:hover:bg-gray-800/70',
                 isCollapsed ? 'justify-center' : 'gap-2.5'
               ]">
              <UTooltip v-if="isCollapsed" :text="$t('nav.newReport')" :popper="{ placement: tooltipPlacement }">
                <span :class="['flex items-center justify-center', isCollapsed ? 'w-5 h-5 text-base' : 'w-5 h-5 text-lg']">
                  <UIcon name="heroicons-plus-circle" />
                </span>
              </UTooltip>
              <template v-else>
                <span :class="['flex items-center justify-center', isCollapsed ? 'w-5 h-5 text-base' : 'w-5 h-5 text-lg']">
                  <UIcon name="heroicons-plus-circle" />
                </span>
                <span v-if="showText" class="font-medium">{{ $t('nav.newReport') }}</span>
              </template>
            </button>
        </li>

        <!-- Collapsed rail only: the expanded sidebar lists reports inline (and its
             "Reports" header links to /reports), so the rail needs its own entry. -->
        <li v-if="isCollapsed">
          <NuxtLink to="/reports" :aria-label="$t('nav.reports')" :class="[
            'flex items-center justify-center px-2.5 py-1.5 w-full rounded-md',
            isRouteActive('/reports') ? 'text-gray-900 dark:text-white bg-gray-200/70 dark:bg-gray-800 font-medium' : 'text-gray-700 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800/70'
          ]">
            <UTooltip :text="$t('nav.reports')" :popper="{ placement: tooltipPlacement }">
              <span class="flex items-center justify-center w-5 h-5 text-base">
                <UIcon name="i-heroicons-document-duplicate" />
              </span>
            </UTooltip>
          </NuxtLink>
        </li>

        <template v-for="item in mainNavItems" :key="item.href">
        <li v-if="item.section && !isCollapsed && (!item.adminOnly || isAdmin)" class="pt-3 pb-1 px-2.5">
          <span class="text-2xs font-medium text-ink-muted uppercase tracking-wider">{{ $t(item.section) }}</span>
        </li>
        <li v-if="(!item.permission || useCan(item.permission)) && (!item.adminOnly || isAdmin) && (!item.canView || item.canView())" :class="[{ hidden: item.hidden }, item.gapBefore ? 'mt-2' : '']">
          <!-- Action item (e.g. Notifications → opens the bell modal) -->
          <button v-if="item.action === 'notifications'" data-testid="notifications-button" @click="notifOpen = true" :class="[
            'flex items-center px-2.5 py-1.5 w-full rounded-md text-gray-700 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800/70',
            isCollapsed ? 'justify-center' : 'gap-2.5'
          ]">
            <UTooltip v-if="isCollapsed" :text="$t(item.label)" :popper="{ placement: tooltipPlacement }">
              <span class="relative flex items-center justify-center w-5 h-5 text-base">
                <UIcon :name="item.icon || 'i-heroicons-bell'" />
                <span v-if="notifUnread" class="absolute -top-1 -right-1 min-w-[14px] h-[14px] px-1 rounded-full bg-red-600 text-white text-2xs font-semibold leading-none flex items-center justify-center ring-2 ring-gray-50 dark:ring-gray-950">{{ notifUnread > 9 ? '9+' : notifUnread }}</span>
              </span>
            </UTooltip>
            <template v-else>
              <span class="flex items-center justify-center w-5 h-5 text-lg">
                <UIcon :name="item.icon || 'i-heroicons-bell'" />
              </span>
              <span v-if="showText" class="flex-1 text-start">{{ $t(item.label) }}</span>
              <span v-if="showText && notifUnread" class="min-w-[18px] h-[18px] px-1 rounded-full bg-red-600 text-white text-2xs font-semibold leading-none flex items-center justify-center">{{ notifUnread > 9 ? '9+' : notifUnread }}</span>
            </template>
          </button>
          <NuxtLink v-else :to="item.href" :class="[
            'flex items-center px-2.5 py-1.5 w-full rounded-md',
            isRouteActive(item.activePath || item.href) ? 'text-gray-900 dark:text-white bg-gray-200/70 dark:bg-gray-800 font-medium' : 'text-gray-700 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800/70',
            isCollapsed ? 'justify-center' : 'gap-2.5'
          ]">
            <UTooltip v-if="isCollapsed" :text="$t(item.label)" :popper="{ placement: tooltipPlacement }">
              <span :class="['flex items-center justify-center', isCollapsed ? 'w-5 h-5 text-base' : 'w-5 h-5 text-lg']">
                <UIcon v-if="item.icon" :name="item.icon" />
                <component v-else-if="item.component" :is="item.component" class="w-[18px] h-[18px]" />
              </span>
            </UTooltip>
            <template v-else>
              <span :class="['flex items-center justify-center', isCollapsed ? 'w-5 h-5 text-base' : 'w-5 h-5 text-lg']">
                <UIcon v-if="item.icon" :name="item.icon" />
                <component v-else-if="item.component" :is="item.component" class="w-[18px] h-[18px]" />
              </span>
              <span v-if="showText">{{ $t(item.label) }}</span>
            </template>
          </NuxtLink>
        </li>
        </template>
      </ul>

      <!-- Projects — shared folders for reports. -->
      <div v-if="!isCollapsed" class="flex flex-col min-h-0 mt-4" :style="projectsSectionStyle">
        <div class="px-2.5 pb-1 shrink-0 flex items-center justify-between group/phdr">
          <!-- The title stays a link to /projects; folding is its own control so
               neither gesture steals the other. -->
          <div class="flex items-center gap-1 min-w-0">
            <button
              type="button"
              @click="projectsOpen = !projectsOpen"
              :aria-expanded="projectsOpen"
              :aria-label="$t('projects.title')"
              class="flex items-center justify-center w-4 h-4 -ms-1 rounded text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800/70"
            >
              <UIcon :name="projectsOpen ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'" class="w-3 h-3 rtl-flip" />
            </button>
            <NuxtLink to="/projects" class="text-2xs font-semibold text-ink-muted uppercase tracking-wider hover:text-gray-700 dark:hover:text-gray-200 transition-colors">{{ $t('projects.title') }}</NuxtLink>
          </div>
          <!-- While a report is in flight, the header explains where to drop it. -->
          <span v-if="draggingReport" class="text-2xs font-medium text-blue-500 dark:text-blue-400 truncate ps-2">{{ $t('projects.dropHint') }}</span>
          <div v-else class="flex items-center gap-1 opacity-0 group-hover/phdr:opacity-100 focus-within:opacity-100 transition-opacity">
            <UTooltip :text="$t('projects.newProject')" :popper="{ placement: 'top' }">
              <button
                type="button"
                name="new-project"
                @click="openCreateProject"
                class="flex items-center justify-center w-5 h-5 rounded text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800/70"
                :aria-label="$t('projects.newProject')"
              >
                <UIcon name="i-heroicons-plus" class="w-3.5 h-3.5" />
              </button>
            </UTooltip>
            <NuxtLink to="/projects" class="inline-flex items-center gap-0.5 text-2xs font-medium text-ink-muted hover:text-gray-700 dark:hover:text-gray-200">
              {{ $t('reports.viewAll') }}<UIcon name="i-heroicons-arrow-right" class="w-3 h-3" />
            </NuxtLink>
          </div>
        </div>
        <ul v-show="projectsOpen" class="sidebar-scroll font-normal text-sm !ps-0 space-y-0.5 -me-1 pe-1" :class="isShortSidebar ? '' : 'flex-1 min-h-0 overflow-y-auto'">
          <!-- Each row is a drop target for a report dragged from the list
               below: dropping files that report into the project without
               leaving the sidebar (the row menu's "Move to project" and its
               modal are unchanged, and remain the touch path). -->
          <li
            v-for="project in projects"
            :key="project.id"
            class="relative group/project rounded-md"
            :class="dropProjectId === project.id ? 'ring-2 ring-blue-400 dark:ring-blue-500 ring-inset bg-blue-50/70 dark:bg-blue-900/20' : ''"
            @dragover="onProjectDragOver($event, project)"
            @dragenter.prevent="onProjectDragEnter(project)"
            @dragleave="onProjectDragLeave($event, project)"
            @drop.prevent="onProjectDrop($event, project)"
          >
            <NuxtLink :to="`/projects/${project.id}`" :class="[
              'flex items-center gap-2 px-2.5 py-1.5 pe-8 w-full rounded-md',
              isRouteActive(`/projects/${project.id}`) ? 'text-gray-900 dark:text-white bg-gray-200/70 dark:bg-gray-800 font-medium' : 'text-gray-700 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800/70'
            ]">
              <!-- Drop cue: the folder opens while a report hovers this row. -->
              <UIcon :name="dropProjectId === project.id ? 'i-heroicons-folder-open' : 'i-heroicons-folder'" class="w-4 h-4 shrink-0" :style="project.color ? { color: project.color } : undefined" :class="!project.color ? 'text-ink-muted' : ''" />
              <span v-text-dir class="flex-1 truncate" @mouseenter="showTitleTip($event, project.name)" @mouseleave="hideTitleTip">{{ project.name }}</span>
              <UIcon v-if="!project.is_owner || project.member_count > 0 || project.access === 'org'" name="i-heroicons-user-group" class="w-3.5 h-3.5 shrink-0 text-gray-300 dark:text-gray-600 group-hover/project:opacity-0 transition-opacity" />
            </NuxtLink>
            <button
              v-if="currentProjectActionsAvailable(project)"
              type="button"
              @click.stop.prevent="openProjectMenu($event, project)"
              class="absolute end-1 top-1/2 -translate-y-1/2 flex items-center justify-center w-6 h-6 rounded-full text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-200/80 dark:hover:bg-gray-700 transition-opacity"
              :class="projectMenuOpen && menuProject?.id === project.id ? 'opacity-100 bg-gray-200/80 dark:bg-gray-700' : 'opacity-0 group-hover/project:opacity-100'"
              :aria-label="$t('projects.rowActions')"
            >
              <UIcon name="i-heroicons-ellipsis-horizontal" class="w-4 h-4" />
            </button>
          </li>
          <li v-if="!projects.length">
            <button
              type="button"
              @click="openCreateProject"
              class="flex items-center gap-2 px-2.5 py-1.5 w-full rounded-md text-xs text-ink-muted hover:text-gray-700 dark:hover:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800/70"
            >
              <UIcon name="i-heroicons-folder-plus" class="w-4 h-4 shrink-0" />
              <span>{{ $t('projects.empty') }}</span>
            </button>
          </li>
        </ul>
      </div>

      <!-- Recent reports — pinned (starred) first; scrolls independently. -->
      <div v-if="!isCollapsed" class="min-h-0 flex flex-col mt-4" :style="reportsSectionStyle">
        <!-- pe-1.5 (not 2.5): centers the w-5 group/sort button on the row
             star / ellipsis column below (~16px from the inline-end edge). -->
        <div class="ps-2.5 pe-1.5 pb-1 shrink-0 flex items-center justify-between group/hdr">
          <div class="flex items-center gap-1 min-w-0">
            <button
              type="button"
              @click="reportsOpen = !reportsOpen"
              :aria-expanded="reportsOpen"
              :aria-label="$t('nav.reports')"
              class="flex items-center justify-center w-4 h-4 -ms-1 rounded text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800/70"
            >
              <UIcon :name="reportsOpen ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'" class="w-3 h-3 rtl-flip" />
            </button>
            <NuxtLink to="/reports" class="text-2xs font-semibold text-ink-muted uppercase tracking-wider hover:text-gray-700 dark:hover:text-gray-200 transition-colors">{{ $t('nav.reports') }}</NuxtLink>
          </div>
          <div class="flex items-center gap-1 shrink-0">
            <NuxtLink to="/reports" class="inline-flex items-center gap-0.5 text-2xs font-medium text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 opacity-0 group-hover/hdr:opacity-100 focus:opacity-100 transition-opacity">
              {{ $t('reports.viewAll') }}<UIcon name="i-heroicons-arrow-right" class="w-3 h-3" />
            </NuxtLink>
            <!-- Group and sort control (reference: Claude's sidebar) — sits at
                 the inline-end of the header, View all next to it. Only once
                 there are reports to group. -->
            <SidebarReportsViewMenu v-if="recentReports.length" />
          </div>
        </div>
        <div v-show="reportsOpen" class="sidebar-scroll -me-1 pe-1" :class="isShortSidebar ? '' : 'flex-1 min-h-0 overflow-y-auto'">
          <ul class="font-normal text-sm !ps-0 space-y-0.5">
            <!-- The draft being composed at /reports/new. There is no report
                 yet, so this row is a placeholder that keeps the rail from
                 looking like the user is nowhere; it disappears the moment the
                 first prompt creates the real report and we navigate to it. -->
            <li v-if="isDraftReportRoute" data-testid="draft-report-row" class="relative rounded-md">
              <div class="flex items-center gap-2 px-2.5 py-1.5 pe-8 w-full rounded-md text-gray-900 dark:text-white bg-gray-200/70 dark:bg-gray-800 font-medium">
                <span class="inline-flex items-center shrink-0">
                  <span class="w-1.5 h-1.5 rounded-full border border-gray-400 dark:border-gray-500"></span>
                </span>
                <span class="flex-1 truncate italic text-gray-500 dark:text-gray-400">{{ $t('reports.newReport') }}</span>
              </div>
            </li>
            <!-- Grouped + sorted per the saved view (useReportGrouping):
                 starred pin to their own group on top; `none` is a flat,
                 header-less list like before. Headers collapse (session-only). -->
            <template v-for="group in groupedRecentReports" :key="'g:' + group.key">
              <!-- Group headers sit a level below the REPORTS section title:
                   softer (medium, normal-case) and slightly inset, so the rail
                   reads as "section → groups → rows". -->
              <li v-if="!group.flat" class="ps-3.5 pe-2 pt-1.5 pb-0.5">
                <button
                  type="button"
                  @click="toggleGroup(group.key)"
                  :aria-expanded="!collapsedGroups.has(group.key)"
                  class="flex items-center gap-1 w-full text-2xs font-medium text-ink-muted tracking-normal hover:text-gray-700 dark:hover:text-gray-200 transition-colors"
                >
                  <UIcon :name="collapsedGroups.has(group.key) ? 'i-heroicons-chevron-right' : 'i-heroicons-chevron-down'" class="w-2.5 h-2.5 shrink-0 rtl-flip" />
                  <span class="truncate">{{ group.label }}</span>
                </button>
              </li>
              <!-- Draggable onto a project row above. The row keeps its place in
                   this list after the move — a project is a label on the report,
                   not a folder it disappears into — and gains the accent strip. -->
              <template v-if="!collapsedGroups.has(group.key)">
                <li
                  v-for="report in group.reports"
                  :key="report.id"
                  class="relative group/report rounded-md"
                  :class="draggingReport?.id === report.id ? 'opacity-50' : ''"
                  draggable="true"
                  @dragstart="startReportDrag($event, report)"
                  @dragend="endReportDrag"
                >
                  <NuxtLink :to="`/reports/${report.id}`" :class="[
                    'flex items-center gap-2 px-2.5 py-1.5 pe-8 w-full rounded-md',
                    isRouteActive(`/reports/${report.id}`) ? 'text-gray-900 dark:text-white bg-gray-200/70 dark:bg-gray-800 font-medium' : 'text-gray-700 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800/70'
                  ]">
                    <!-- Status dot in a fixed leading cell: keeps every row's dot —
                         and the title after it — column-aligned. Always rendered
                         (show-idle → hollow ring when idle). -->
                    <span class="inline-flex items-center shrink-0">
                      <ReportStatusDot :report-id="report.id" show-idle />
                    </span>
                    <span v-text-dir
                      class="flex-1 truncate"
                      :class="{ 'report-title-reveal': titledReportIds.has(report.id) }"
                      @mouseenter="showTitleTip($event, report.title)"
                      @mouseleave="hideTitleTip"
                    >{{ report.title || $t('reports.untitled') }}</span>
                  </NuxtLink>
                  <!-- Project membership: a thin color rule at the leading edge
                       (replaces the old project-tinted icon). Outside the flex flow
                       so the dot column stays aligned on non-project rows. Rendered
                       for any project — pre-palette folders have no color of their
                       own, and an invisible strip would read as "the move failed". -->
                  <span
                    v-if="report.project"
                    class="absolute start-0.5 top-1/2 -translate-y-1/2 w-0.5 h-4 rounded-full pointer-events-none transition-colors"
                    :class="!report.project.color ? 'bg-gray-300 dark:bg-gray-600' : ''"
                    :style="report.project.color ? { backgroundColor: report.project.color } : undefined"
                  ></span>
                  <!-- Trailing star at rest; fades on hover (or when the row menu is
                       open) so the actions ellipsis takes the same spot.
                       pointer-events-none so the underlying link stays clickable. -->
                  <UIcon
                    v-if="report.is_starred"
                    name="i-heroicons-star-solid"
                    class="absolute end-2 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-amber-400 pointer-events-none transition-opacity"
                    :class="(reportMenuOpen && menuReport?.id === report.id) ? 'opacity-0' : 'opacity-100 group-hover/report:opacity-0'"
                  />
                  <!-- Hover actions: ellipsis circle → teleported menu (see below) -->
                  <button
                    type="button"
                    @click.stop.prevent="openReportMenu($event, report)"
                    class="absolute end-1 top-1/2 -translate-y-1/2 flex items-center justify-center w-6 h-6 rounded-full text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-200/80 dark:hover:bg-gray-700 transition-opacity"
                    :class="reportMenuOpen && menuReport?.id === report.id ? 'opacity-100 bg-gray-200/80 dark:bg-gray-700' : 'opacity-0 group-hover/report:opacity-100'"
                    :aria-label="$t('reports.rowActions')"
                  >
                    <UIcon name="i-heroicons-ellipsis-horizontal" class="w-4 h-4" />
                  </button>
                </li>
              </template>
            </template>
            <li v-if="!recentReports.length" class="px-2.5 py-1.5 text-xs text-ink-muted">
              {{ $t('reports.empty') }}
            </li>
          </ul>
        </div>
      </div>
        </div>
        </Transition>
      </div>

      <ul class="font-normal text-sm !ps-0 shrink-0 mt-auto pt-2">
        <li v-for="item in bottomNavItems" :key="item.href">
          <a v-if="item.external" :href="item.href" target="_blank" rel="noopener noreferrer" :class="[
            'flex items-center px-2.5 py-1.5 w-full rounded-md',
            'text-gray-700 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800/70',
            isCollapsed ? 'justify-center' : 'gap-2.5'
          ]">
            <UTooltip v-if="isCollapsed" :text="$t(item.label)" :popper="{ placement: tooltipPlacement }">
              <span :class="['flex items-center justify-center', isCollapsed ? 'w-5 h-5 text-base' : 'w-5 h-5 text-lg']">
                <component v-if="item.component" :is="item.component" class="w-[18px] h-[18px]" />
                <UIcon v-else-if="item.icon" :name="item.icon" />
              </span>
            </UTooltip>
            <template v-else>
              <span :class="['flex items-center justify-center', isCollapsed ? 'w-5 h-5 text-base' : 'w-5 h-5 text-lg']">
                <component v-if="item.component" :is="item.component" class="w-[18px] h-[18px]" />
                <UIcon v-else-if="item.icon" :name="item.icon" />
              </span>
              <span v-if="showText">{{ $t(item.label) }}</span>
            </template>
          </a>
          <NuxtLink v-else :to="item.href" :class="[
            'flex items-center px-2.5 py-1.5 w-full rounded-md',
            isRouteActive(item.activePath || item.href) ? 'text-gray-900 dark:text-white bg-gray-200/70 dark:bg-gray-800 font-medium' : 'text-gray-700 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800/70',
            isCollapsed ? 'justify-center' : 'gap-2.5'
          ]">
            <UTooltip v-if="isCollapsed" :text="$t(item.label)" :popper="{ placement: tooltipPlacement }">
              <span :class="['flex items-center justify-center', isCollapsed ? 'w-5 h-5 text-base' : 'w-5 h-5 text-lg']">
                <component v-if="item.component" :is="item.component" class="w-[18px] h-[18px]" />
                <UIcon v-else-if="item.icon" :name="item.icon" />
              </span>
            </UTooltip>
            <template v-else>
              <span :class="['flex items-center justify-center', isCollapsed ? 'w-5 h-5 text-base' : 'w-5 h-5 text-lg']">
                <component v-if="item.component" :is="item.component" class="w-[18px] h-[18px]" />
                <UIcon v-else-if="item.icon" :name="item.icon" />
              </span>
              <span v-if="showText">{{ $t(item.label) }}</span>
            </template>
          </NuxtLink>
        </li>
        <li>
          <UDropdown :items="userDropdownItems" :popper="{ placement: 'top-start' }" class="block w-full"
            :ui="{ width: 'w-56', item: { size: 'text-sm', padding: 'px-2 py-1.5', icon: { base: 'flex-shrink-0 w-4 h-4' } } }">
            <template #item="{ item }">
              <template v-if="item.kind === 'quota' && myQuota">
                <span class="flex flex-col gap-2 w-full py-0.5 text-start">
                  <span v-for="row in myQuota.rows" :key="row.key" class="flex flex-col gap-1">
                    <span class="flex items-baseline justify-between gap-2">
                      <span class="text-2xs text-gray-500 dark:text-gray-400">{{ row.label }}</span>
                      <span
                        class="text-2xs tabular-nums"
                        :class="row.blocked ? 'font-semibold text-red-600 dark:text-red-400'
                          : row.near ? 'font-medium text-amber-700 dark:text-amber-400'
                          : 'text-gray-700 dark:text-gray-200'"
                      >{{ row.usedLabel }} / {{ row.limitLabel }}</span>
                    </span>
                    <span class="h-1 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden">
                      <span
                        class="block h-full rounded-full"
                        :class="row.blocked ? 'bg-red-500'
                          : row.near ? 'bg-amber-500' : 'bg-gray-300 dark:bg-gray-600'"
                        :style="{ width: row.barWidth }"
                      ></span>
                    </span>
                  </span>
                  <span class="text-2xs text-ink-muted">{{ myQuotaResetLabel }}</span>
                </span>
              </template>
              <template v-else>
                <component v-if="item.iconComponent" :is="item.iconComponent" class="w-4 h-4 shrink-0 text-ink-muted" />
                <UIcon v-else-if="item.icon" :name="item.icon" class="w-4 h-4 shrink-0 text-ink-muted" />
                <span v-else class="w-4 h-4 shrink-0"></span>
                <span class="truncate text-gray-700 dark:text-gray-200">{{ item.label }}</span>
              </template>
            </template>
             <button :class="[
               'flex px-2.5 py-1.5 w-full rounded-md text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800/70',
               isCollapsed ? 'flex-col items-center justify-center gap-1' : 'gap-2.5',
               // With a quota the row is two lines tall, and centring would sink
               // the avatar and the chevron to the middle of both. Aligning to
               // the top keeps all three on the name's line, where they read as
               // one row with the bar tucked underneath.
               !isCollapsed && myQuota ? 'items-start' : '',
               !isCollapsed && !myQuota ? 'items-center' : ''
             ]">
              <UTooltip v-if="isCollapsed" :text="$t('nav.loggedInAs', { name: currentUserName })" :popper="{ placement: tooltipPlacement }">
                <img v-if="userImageUrl" :src="userImageUrl" alt="" class="w-5 h-5 rounded-full object-cover bg-surface-muted" />
                <div v-else class="flex items-center justify-center w-5 h-5 bg-blue-600 text-white text-2xs font-bold rounded-full">
                  {{ userInitial }}
                </div>
              </UTooltip>
              <!-- Collapsed rail: no room for the number, but the bar still
                   fits under the avatar, so a blocked member is not left
                   without any signal at all. -->
              <span
                v-if="isCollapsed && myQuota"
                class="block w-5 h-1 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden"
              >
                <span
                  class="block h-full rounded-full"
                  :class="myQuota.blocked
                    ? 'bg-red-500'
                    : myQuota.near ? 'bg-amber-500' : 'bg-gray-300 dark:bg-gray-600'"
                  :style="{ width: myQuota.barWidth }"
                ></span>
              </span>
              <template v-else-if="!isCollapsed">
                <img v-if="userImageUrl" :src="userImageUrl" alt="" class="w-5 h-5 rounded-full object-cover bg-surface-muted shrink-0" />
                <div v-else class="flex items-center justify-center w-5 h-5 bg-blue-600 text-white text-2xs font-bold rounded-full shrink-0">
                  {{ userInitial }}
                </div>
                <!-- Name, and under it the member's own quota. Inside this
                     button rather than on a row of its own: the quota belongs
                     to the person named right above it, and the pairing says
                     so without a label. Members without a quota see only the
                     name, exactly as before. -->
                <!-- text-start is load-bearing: a <button> centres its text by
                     default, which went unnoticed while the name was a plain
                     flex item sized to its content. As a stretched column child
                     it fills the width, and the centring became visible. -->
                <span v-if="showText" class="flex flex-col min-w-0 flex-1 gap-1 text-start">
                  <span class="truncate">{{ currentUserName }}</span>
                  <span v-if="myQuota" class="flex items-center gap-1.5">
                    <span class="flex-1 h-1 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden">
                      <span
                        class="block h-full rounded-full transition-all duration-500"
                        :class="myQuota.blocked
                          ? 'bg-red-500'
                          : myQuota.near ? 'bg-amber-500' : 'bg-gray-300 dark:bg-gray-600'"
                        :style="{ width: myQuota.barWidth }"
                      ></span>
                    </span>
                    <span
                      class="text-2xs shrink-0 whitespace-nowrap tabular-nums"
                      :class="myQuota.blocked ? 'font-semibold text-red-600 dark:text-red-400'
                        : myQuota.near ? 'font-medium text-amber-700 dark:text-amber-400'
                        : 'text-ink-muted'"
                    >{{ myQuota.percentLabel }}</span>
                  </span>
                </span>
                <UIcon v-if="showText" name="i-heroicons-chevron-up-down" class="ms-auto w-4 h-4 text-ink-muted shrink-0" />
              </template>
            </button>
          </UDropdown>
        </li>
        <!-- App version — bottom-left of the sidebar (centered when collapsed).
             Clicking it opens the changelog modal. -->
        <li v-if="version">
          <button
            type="button"
            name="app-version"
            @click="showChangelogModal = true"
            :class="[
              'flex items-center w-full py-1 text-2xs text-ink-muted hover:text-gray-900 dark:hover:text-white transition-colors',
              isCollapsed ? 'justify-center px-0' : 'px-3'
            ]"
            :aria-label="$t('nav.version')"
          >
            <UTooltip :text="$t('changelog.title')" :popper="{ placement: tooltipPlacement }">
              <span>v{{ version }}</span>
            </UTooltip>

          </button>

        </li>
      </ul>
    </div>

  </aside>

  <div :class="['min-h-dvh', isResizingSidebar ? '' : 'transition-all duration-300', isCollapsed ? 'sm:ms-14' : 'content-offset-resizable', contentPadClass]">
    <UNotifications />

    <slot />
  </div>

  <McpModal v-if="showMcpModal" v-model="showMcpModal" />

  <UserProfileModal v-if="showProfileModal" v-model="showProfileModal" />
  <OrganizationCreateOrganizationModal v-if="canCreateOrganization" v-model="showCreateOrganizationModal" />

  <ChangelogModal v-model="showChangelogModal" />

  <!-- Sidebar report actions: share / rename / delete (singletons bound to menuReport) -->
  <!-- Teleported to body so it escapes the sidebar's transform/overflow clipping. -->
  <Teleport to="body">
    <!-- Non-blocking layer (pointer-events-none): an outside press closes the
         menu via useDismissOnOutsidePress AND still reaches its target. -->
    <div v-if="reportMenuOpen" class="fixed inset-0 z-[70] pointer-events-none">
      <div
        ref="reportMenuPanel"
        class="absolute pointer-events-auto w-52 py-1 bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-lg shadow-lg text-sm"
        :style="{ top: reportMenuPos.y + 'px', left: reportMenuPos.x + 'px' }"
        @click.stop
      >
        <button
          v-for="(action, i) in currentReportActions"
          :key="i"
          type="button"
          class="flex items-center gap-2 w-full px-3 py-1.5 text-start hover:bg-gray-100 dark:hover:bg-gray-800"
          :class="action.danger ? 'text-red-500 dark:text-red-400' : 'text-gray-700 dark:text-gray-200'"
          @click="reportMenuOpen = false; action.click()"
        >
          <UIcon :name="action.icon" class="w-4 h-4 shrink-0" :class="action.danger ? 'text-red-500 dark:text-red-400' : 'text-ink-muted'" />
          <span class="truncate">{{ action.label }}</span>
        </button>
      </div>
    </div>
  </Teleport>

  <!-- Full-title tooltip for truncated sidebar report/project names. Teleported
       so it escapes the sidebar's overflow clipping; sits beside the sidebar
       (right in LTR, left in RTL) so it never covers neighbouring rows. -->
  <Teleport to="body">
    <div
      v-if="titleTip"
      v-text-dir
      role="tooltip"
      class="fixed z-[60] max-w-xs px-2 py-1 rounded-md shadow ring-1 ring-gray-200 dark:ring-gray-800 text-xs leading-snug break-words pointer-events-none bg-white text-gray-900 dark:bg-gray-900 dark:text-white"
      :style="titleTip.style"
    >{{ titleTip.text }}</div>
  </Teleport>

  <!-- Sidebar project actions: rename / delete (teleported like the report menu) -->
  <Teleport to="body">
    <div v-if="projectMenuOpen" class="fixed inset-0 z-[70] pointer-events-none">
      <div
        ref="projectMenuPanel"
        class="absolute pointer-events-auto w-52 py-1 bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-lg shadow-lg text-sm"
        :style="{ top: projectMenuPos.y + 'px', left: projectMenuPos.x + 'px' }"
        @click.stop
      >
        <button
          v-for="(action, i) in currentProjectActions"
          :key="i"
          type="button"
          class="flex items-center gap-2 w-full px-3 py-1.5 text-start hover:bg-gray-100 dark:hover:bg-gray-800"
          :class="action.danger ? 'text-red-500 dark:text-red-400' : 'text-gray-700 dark:text-gray-200'"
          @click="projectMenuOpen = false; action.click()"
        >
          <UIcon :name="action.icon" class="w-4 h-4 shrink-0" :class="action.danger ? 'text-red-500 dark:text-red-400' : 'text-ink-muted'" />
          <span class="truncate">{{ action.label }}</span>
        </button>
      </div>
    </div>
  </Teleport>

  <!-- Create / rename project -->
  <UModal v-model="projectDialogOpen">
    <div class="p-4">
      <h3 class="text-base font-semibold text-gray-900 dark:text-white">
        {{ projectDialogMode === 'create' ? $t('projects.createTitle') : $t('projects.renameTitle') }}
      </h3>
      <input v-text-dir
        v-model="projectDialogName"
        type="text"
        :placeholder="$t('projects.namePlaceholder')"
        class="mt-3 w-full h-9 px-3 text-sm bg-gray-50 dark:bg-gray-800 border border-gray-200 dark:border-gray-700 dark:text-gray-100 rounded-md outline-none focus:border-gray-400"
        @keyup.enter="submitProjectDialog"
      />
      <p v-if="projectDialogMode === 'create'" class="mt-2 text-xs text-ink-muted">
        {{ $t('projects.createHint') }}
      </p>
      <div class="flex justify-end gap-2 mt-4">
        <button class="px-3 py-1.5 text-sm rounded-md border border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800" @click="projectDialogOpen = false">{{ $t('common.cancel') }}</button>
        <button class="px-3 py-1.5 text-sm rounded-md bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50" :disabled="!projectDialogName.trim() || projectDialogBusy" @click="submitProjectDialog">
          {{ projectDialogMode === 'create' ? $t('projects.create') : $t('common.save') }}
        </button>
      </div>
    </div>
  </UModal>

  <!-- Delete project (reports survive, back to root) -->
  <UModal v-model="projectDeleteOpen">
    <div class="p-4">
      <h3 class="text-base font-semibold text-gray-900 dark:text-white">{{ $t('projects.deleteTitle') }}</h3>
      <!-- Honest impact: reports/dashboards are archived (not destroyed),
           automations are stopped, files are only unlinked from the project. -->
      <p class="mt-2 text-sm text-gray-500 dark:text-gray-400">{{ $t('projects.deleteImpact', {
        reports: projectDialogTarget?.report_count ?? 0,
        dashboards: projectDialogTarget?.dashboard_count ?? 0,
        automations: projectDialogTarget?.automation_count ?? 0,
        files: projectDialogTarget?.files?.length ?? 0,
      }) }}</p>
      <div class="flex justify-end gap-2 mt-4">
        <button class="px-3 py-1.5 text-sm rounded-md border border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800" @click="projectDeleteOpen = false">{{ $t('common.cancel') }}</button>
        <button class="px-3 py-1.5 text-sm rounded-md bg-red-600 text-white hover:bg-red-700 disabled:opacity-50" :disabled="projectDeleteBusy" @click="doDeleteProject">{{ $t('common.delete') }}</button>
      </div>
    </div>
  </UModal>

  <!-- Move report to project -->
  <UModal v-model="moveOpen">
    <div class="p-4">
      <h3 class="text-base font-semibold text-gray-900 dark:text-white">{{ $t('projects.moveToProject') }}</h3>
      <div class="mt-3 max-h-64 overflow-y-auto space-y-0.5">
        <button
          v-for="project in projects"
          :key="project.id"
          type="button"
          class="flex items-center gap-2 w-full px-2.5 py-2 rounded-md text-sm text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-50"
          :disabled="moveBusy || moveTargetReport?.project_id === project.id"
          @click="doMoveReport(project.id)"
        >
          <UIcon name="i-heroicons-folder" class="w-4 h-4 shrink-0" :style="project.color ? { color: project.color } : undefined" :class="!project.color ? 'text-ink-muted' : ''" />
          <span v-text-dir class="flex-1 truncate text-start">{{ project.name }}</span>
          <span v-if="isProjectShared(project)" class="text-2xs text-ink-muted">{{ $t('projects.sharedBadge') }}</span>
          <UIcon v-if="moveTargetReport?.project_id === project.id" name="i-heroicons-check" class="w-4 h-4 text-blue-500 shrink-0" />
        </button>
        <button
          v-if="moveTargetReport?.project_id"
          type="button"
          class="flex items-center gap-2 w-full px-2.5 py-2 rounded-md text-sm text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-50"
          :disabled="moveBusy"
          @click="doMoveReport(null)"
        >
          <UIcon name="i-heroicons-folder-minus" class="w-4 h-4 shrink-0 text-ink-muted" />
          <span class="flex-1 truncate text-start">{{ $t('projects.removeFromProject') }}</span>
        </button>
        <div v-if="!projects.length" class="px-2.5 py-3 text-xs text-ink-muted">
          {{ $t('projects.moveNoProjects') }}
        </div>
      </div>
      <p v-if="projects.some(isProjectShared)" class="mt-2 text-2xs text-ink-muted">
        {{ $t('projects.moveShareDisclosure') }}
      </p>
      <div class="flex justify-between items-center gap-2 mt-3 pt-3 border-t border-gray-100 dark:border-gray-800">
        <button class="inline-flex items-center gap-1 text-xs text-gray-500 dark:text-gray-400 hover:text-gray-800 dark:hover:text-gray-200" @click="moveOpen = false; openCreateProject()">
          <UIcon name="i-heroicons-plus" class="w-3.5 h-3.5" />{{ $t('projects.newProject') }}
        </button>
        <button class="px-3 py-1.5 text-sm rounded-md border border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800" @click="moveOpen = false">{{ $t('common.cancel') }}</button>
      </div>
    </div>
  </UModal>

  <ShareConversationModal v-if="menuReport" v-model="shareOpen" :report="menuReport" no-trigger />

  <UModal v-model="renameOpen">
    <div class="p-4">
      <h3 class="text-base font-semibold text-gray-900 dark:text-white">{{ $t('reports.renameTitle') }}</h3>
      <input v-text-dir
        v-model="renameTitle"
        type="text"
        :placeholder="$t('reports.renamePlaceholder')"
        class="mt-3 w-full h-9 px-3 text-sm bg-gray-50 dark:bg-gray-800 border border-gray-200 dark:border-gray-700 dark:text-gray-100 rounded-md outline-none focus:border-gray-400"
        @keyup.enter="doRename"
      />
      <div class="flex justify-end gap-2 mt-4">
        <button class="px-3 py-1.5 text-sm rounded-md border border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800" @click="renameOpen = false">{{ $t('common.cancel') }}</button>
        <button class="px-3 py-1.5 text-sm rounded-md bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50" :disabled="!renameTitle.trim() || renaming" @click="doRename">{{ $t('common.save') }}</button>
      </div>
    </div>
  </UModal>

  <UModal v-model="deleteOpen">
    <div class="p-4">
      <h3 class="text-base font-semibold text-gray-900 dark:text-white">{{ $t('reports.deleteTitle') }}</h3>
      <p class="mt-2 text-sm text-gray-500 dark:text-gray-400">{{ $t('reports.deleteBody') }}</p>
      <!-- Never-published dashboards go with the conversation (phase 7);
           published ones stay, losing changes not yet published. -->
      <p v-if="deleteNotesShown.deleted.length" class="mt-2 text-xs text-amber-700 dark:text-amber-400" data-testid="delete-unpublished-dashboards">
        {{ $t('reports.deleteUnpublishedDashboards', { names: deleteNotesShown.deleted.join(', ') }) }}
      </p>
      <p v-if="deleteNotesShown.losesChanges.length" class="mt-2 text-xs text-amber-700 dark:text-amber-400" data-testid="delete-loses-changes">
        {{ $t('reports.deleteLosesUnpublishedChanges', { names: deleteNotesShown.losesChanges.join(', ') }) }}
      </p>
      <!-- Other conversations keep editing it (collab01): it stays as it is. -->
      <p v-if="deleteNotesShown.othersEditing.length" class="mt-2 text-xs text-gray-500 dark:text-gray-400" data-testid="delete-others-editing">
        {{ $t('dashboardCollab.conversation.deleteOthersEditing', { names: deleteNotesShown.othersEditing.join(', ') }) }}
      </p>
      <div class="flex justify-end gap-2 mt-4">
        <button class="px-3 py-1.5 text-sm rounded-md border border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800" @click="deleteOpen = false">{{ $t('common.cancel') }}</button>
        <button class="px-3 py-1.5 text-sm rounded-md bg-red-600 text-white hover:bg-red-700 disabled:opacity-50" :disabled="deleting" @click="doDelete">{{ $t('common.delete') }}</button>
      </div>
    </div>
  </UModal>

  <!-- Per-user notification inbox (bell in the sidebar) -->
  <NotificationModal />

  <!-- Global ⌘K / Ctrl+K command palette -->
  <CommandPalette />
  </div>
</template>

<script setup lang="ts">
import SharedTaskInvites from '~/components/automations/SharedTaskInvites.vue'
  import { markRaw } from 'vue'
  import McpIcon from '~/components/icons/McpIcon.vue'
  import GithubIcon from '~/components/icons/GithubIcon.vue'
  import ActivityIcon from '~/components/icons/ActivityIcon.vue'
  import SidebarIcon from '~/components/icons/SidebarIcon.vue'
  import McpModal from '~/components/McpModal.vue'
  import UserProfileModal from '~/components/UserProfileModal.vue'
  import NotificationModal from '~/components/NotificationModal.vue'
  import ChangelogModal from '~/components/ChangelogModal.vue'
  import { useCan, useCanAny, useCanAccessMonitoring } from '~/composables/usePermissions'
  import { useAdminNav, isAdminRoute, useAdminReturnPath } from '~/composables/useAdminNav'
  import AdminSidebarNav from '~/components/AdminSidebarNav.vue'

  const { isMcpEnabled } = useOrgSettings()
  const showMcpModal = ref(false)
  const showProfileModal = ref(false)
  const showChangelogModal = ref(false)

  // Sidebar search button opens the global ⌘K command palette.
  const { open: openCommandPalette } = useCommandPalette()

  // Notification inbox (shared state with NotificationModal + the sidebar bell).
  const { isOpen: notifOpen, unread: notifUnread, fetchCount: fetchNotifCount } = useNotifications()
  let notifPollTimer: any = null
  onMounted(() => {
    fetchNotifCount()
    notifPollTimer = setInterval(fetchNotifCount, 60000)
  })
  onBeforeUnmount(() => { if (notifPollTimer) clearInterval(notifPollTimer) })
  // Resync the badge when the inbox closes (read/dismiss may have changed it).
  watch(notifOpen, (open) => { if (!open) fetchNotifCount() })

  const route = useRoute()

  // ---- Admin console mode -------------------------------------------------
  // Purely route-driven: any /settings page swaps the sidebar to the admin nav.
  const isAdminMode = computed(() => isAdminRoute(route.path))
  // Slide forward (into the console) or back (out of it). Read at render time,
  // so it already reflects the new state when the swap plays.
  const adminNavTransition = computed(() => isAdminMode.value ? 'navswap-forward' : 'navswap-back')
  // No entrance animation on first paint; only for a swap the user caused.
  const sidebarSwapReady = ref(false)
  onMounted(() => requestAnimationFrame(() => { sidebarSwapReady.value = true }))
  // Remember where the user was before entering the console, for "Back to app".
  const adminReturnPath = useAdminReturnPath()
  watch(() => route.fullPath, () => {
    if (!isAdminRoute(route.path)) adminReturnPath.value = route.fullPath
  }, { immediate: true })

  const isRouteActive = (path: string) => {
    if (path === '/') return route.path === '/'
    return route.path === path || route.path.startsWith(path + '/')
  }
  watch(() => route.fullPath, () => {
    showMcpModal.value = false
    showProfileModal.value = false
    showChangelogModal.value = false
    notifOpen.value = false
  })

  interface NavItem {
    href: string
    label: string
    icon?: string
    component?: any
    hidden?: boolean
    adminOnly?: boolean
    permission?: string
    section?: string
    gapBefore?: boolean
    action?: 'notifications'
    external?: boolean
    activePath?: string
    // Visibility predicate for items whose gate isn't a single org permission
    // (e.g. Monitoring: org admin OR manager of any agent). Evaluated during
    // render, so it stays reactive to the permission map.
    canView?: () => boolean
  }
  // The admin console's pages come from one shared list (useAdminNav) — the
  // same one the admin sidebar renders — so the Admin link can (a) hide itself
  // when no page is reachable and (b) deep-link to the first reachable page,
  // and clicking it never lands on a page the user gets redirected out of.
  const { firstAccessibleItem: firstAccessibleSettingsTab, adminLanding } = useAdminNav()

  // Admin-level permissions that justify surfacing the Admin entry at all.
  // `view_members` is deliberately absent: it is baseline for every org member
  // (see BASELINE_PERMISSIONS in app/core/permissions_registry.py), so keying
  // visibility off the reachable-tab list alone put an Admin button in every
  // ordinary member's sidebar, linking to a read-only user list. A non-admin
  // gets no Admin entry.
  const adminAreaPermissions = [
    'manage_members',
    'manage_service_accounts',
    'manage_settings',
    'manage_llm',
    'view_audit_logs',
    'manage_identity_providers',
    // Harness builders manage their harnesses under Admin > Harnesses.
    'create_harnesses',
  ]
  const canAccessAdminArea = computed(() =>
    adminAreaPermissions.some(permission => useCan(permission)) || isScopedManagerOnly.value
  )
  // A group manager holds `manage_members` on their group(s) only, and a
  // provider manager `manage` on their LLM provider(s) only — not org-wide, so
  // none of the permissions above match. The entry still shows for them;
  // `adminLanding` opens it on Groups or LLM.
  const isScopedManagerOnly = computed(() =>
    !adminAreaPermissions.some(permission => useCan(permission))
      && (useCanAny('manage_members', 'group') || useCanAny('manage_llm', 'llm_provider'))
  )

  const mainNavItems: NavItem[] = [
    { href: '/automations', icon: 'heroicons-bolt', label: 'nav.automations' },
    { href: '/dashboards', icon: 'heroicons-chart-bar-square', label: 'nav.dashboards' },
    { href: 'notifications', action: 'notifications', icon: 'heroicons-bell', label: 'nav.notifications' },
    { href: '/agents', icon: 'heroicons-cube', label: 'nav.agents', gapBefore: true },
    { href: '/prompts', icon: 'heroicons-book-open', label: 'nav.prompts' },
    { href: '/files', icon: 'heroicons-document-duplicate', label: 'nav.files', hidden: true },
    // Monitoring is no longer admin-only: an agent manager gets the same console
    // scoped to the agents they manage (see useCanAccessMonitoring).
    { href: '/monitoring', component: ActivityIcon, label: 'nav.monitoring', canView: useCanAccessMonitoring },
  ]

  const bottomNavItems = computed<NavItem[]>(() => {
    const items: NavItem[] = []
    // The Settings entry was always shown but hard-linked to /settings/members,
    // which requires `view_members`. A user on a custom role without that perm
    // would click it and get silently bounced to '/' by permissions.global.ts —
    // i.e. "the Settings button does nothing". Only surface it when the user
    // holds an actual admin permission AND can reach a settings tab, and point
    // it at the first one they can open.
    const tab = firstAccessibleSettingsTab.value
    // Inside the console the sidebar already is the admin nav, with its own
    // "Back to app" — a second Admin entry would only point at itself.
    if (tab && canAccessAdminArea.value && !isAdminMode.value) {
      items.push({ href: adminLanding.value || `/settings/${tab.name}`, activePath: '/settings', icon: 'heroicons-cog-6-tooth', label: 'nav.admin' })
    }
    return items
  })
  
  // Agent management
  const { initAgent, initAgentPreference, agents, hasAgents } = useAgent()

  // Projects (shared folders) shown above the recent reports list.
  const { projects, fetchProjects, createProject, updateProject, deleteProject, moveReport } = useProjects()
  const { activeProjectId } = useNewReportProjectContext()
  const { fetchActivity, sortByActivity, openStream } = useReportActivity()


  // The organization's branding is painted by plugins/brand-theme.client.ts;
  // the layout only needs the one piece that is text.
  const { tagline: brandTagline, showOrgName: brandShowOrgName } = useBrandTheme()
  const workspaceIconUrl = computed<string | null>(() => {
    const orgId = organization.value?.id
    const orgs = (currentUser.value as any)?.organizations || []
    const org = orgs.find((o: any) => o.id === orgId) || orgs[0]
    return org?.icon_url || null
  })
  /*
   * A logo that already spells the organization's name does not need the name
   * printed beside it (Settings → Branding, "Show organization name"). The
   * option only bites when there IS a logo: with the stock mark, the name is
   * the one thing that says whose workspace this is. The logo then takes the
   * room the name gave up, and carries the name as its alt text and tooltip.
   */
  const hideOrgName = computed(() => !brandShowOrgName.value && !!workspaceIconUrl.value)
  const workspaceLogoClass = computed(() => hideOrgName.value
    ? 'max-h-12 max-w-[156px] object-contain shrink-0'
    : 'max-h-6 max-w-[84px] object-contain shrink-0')
  const logoAlt = computed(() => (hideOrgName.value && organization.value?.name) || 'BOW')

  // Shared by both workspace-header variants (plain home link vs. org-switcher
  // trigger) so their styling can't drift apart.
  const workspaceButtonClass = computed(() => [
    'flex items-center text-gray-700 group min-w-0 rounded-md hover:bg-gray-100 dark:hover:bg-gray-800/70 transition-colors',
    isCollapsed.value ? 'justify-center p-1' : 'gap-2 px-2.5 py-1',
  ])
  const { signIn, signOut, token, data: currentUser, status, lastRefreshedAt, getSession } = useAuth()
  const { organization, setOrganization } = useOrganization()
  const { onboarding, fetchOnboarding } = useOnboarding()
  const canModifySettings = computed(() => useCan('manage_settings'))
  // Banner visibility is shared via useTopBanner so full-height views (Agents)
  // can subtract the banner height from their own 100vh box.
  // bannerHeight is exposed to full-height views as --top-banner (assets/css/layout.css).
  const { showGlobalOnboardingBanner, showLicenseBanner, showInviteBanner, showTopBanner, bannerHeight } = useTopBanner()

  // Unanswered shared scheduled tasks (the invite bar). Loaded once signed in,
  // and again whenever the unread count moves (a share just arrived, or one
  // was answered from the bell).
  const { load: loadSharedTaskInvites } = useSharedTaskInvites()
  const { unread: unreadNotifications } = useNotifications()
  const { isExcel: inExcelForInvites } = useExcel()
  watch([() => status.value, () => organization.value?.id, () => unreadNotifications.value], ([st, orgId]) => {
    if (st === 'authenticated' && orgId && !inExcelForInvites.value) loadSharedTaskInvites()
  }, { immediate: true })

  const showGlobalOnboardingBannerText = computed(() => {
    const ob = onboarding.value as any
    if (!ob) return t('banner.continueOnboarding')
    return ob.current_step === 'llm_configured' ? t('banner.configureLlm') : t('banner.connectFirstDataSource')
  })

  const showGlobalOnboardingBannerLink = computed(() => {
    const ob = onboarding.value as any
    if (!ob) return '/onboarding'
    return ob.current_step === 'llm_configured' ? '/onboarding/llm' : '/onboarding/data'
  })

  // License expiry countdown banner. Shown to everyone (an expired license affects the
  // whole org), but only admins get the clickable link to the license settings page.
  const { isExpired: licenseExpired, isExpiringSoon, daysUntilExpiry } = useEnterprise()
  const licenseBannerText = computed<string>(() => {
    if (licenseExpired.value) return t('settings.licensePage.banner.expired')
    return t('settings.licensePage.banner.expiring', { days: daysUntilExpiry.value ?? 0 })
  })

  const { isExcel } = useExcel()
  const { isMobile } = useMobile()
  const router = useRouter()
  const { $intercom } = useNuxtApp()

  onMounted(async () => {
    openStream() // live badge/sort updates for every list surface
    hydrateSidebarReportsView() // apply the saved group/sort choice before paint
    try {
      const inOnboarding = route.path.startsWith('/onboarding')
      if (!inOnboarding) {
        // Fetch onboarding and agents in parallel for faster load
        await Promise.all([
          fetchOnboarding({ in_onboarding: false }),
          initAgent(),
          // The user's saved agent scope (membership-backed). Loaded here, not
          // on the home page, because "New report" in this sidebar creates a
          // report from it too.
          initAgentPreference(),
          fetchRecentReports(),
          fetchProjects()
        ])
      }
    } catch {}

    // Hydrate locale from org config. Runs once per full page load —
    // the user's personal choice (stored under `bow.locale`) always
    // wins; we only apply the org override when they haven't picked
    // anything. Executes here rather than in the i18n plugin because
    // useMyFetch needs the session + org state that are only ready
    // after mount.
    try {
      const stored = typeof localStorage !== 'undefined' ? localStorage.getItem('bow.locale') : null
      if (!stored) {
        const resp = await useMyFetch('/api/organization/locale')
        const body = resp.data?.value as any
        const effective = body?.effective_locale
        // Awaited: $setLocale resolves once the catalogue chunk has loaded and
        // the locale is actually applied, so failures surface in the catch.
        const setLocale = (useNuxtApp() as any).$setLocale as ((c: string) => Promise<void>) | undefined
        if (effective && typeof setLocale === 'function') await setLocale(effective)
      }
    } catch {
      // non-fatal; user can still pick manually via the settings picker
    }
  })
  const { version, environment, app_url, intercom } = useRuntimeConfig().public
  
  // Sidebar collapse state (shared via composable). The desktop sidebar and the
  // mobile off-canvas drawer are the SAME <aside>. The raw collapse state is a
  // desktop affordance; when the drawer is open on mobile we always want the
  // full expanded layout (labels, left-aligned) inside the wide w-72 drawer —
  // never the icon-only collapsed rendering. So the template binds to these
  // "effective" computeds, which force expanded while the mobile drawer is open.
  // On desktop mobileOpen is always false, so they equal the raw values and the
  // desktop rendering is unchanged.
  const {
    isCollapsed: rawCollapsed, showText: rawShowText, toggle: toggleSidebar,
    mobileOpen, openMobile, closeMobile,
    width: sidebarWidth, isResizing: isResizingSidebar,
    loadWidth: loadSidebarWidth, setWidth: setSidebarWidth,
    saveWidth: saveSidebarWidth, resetWidth: resetSidebarWidth
  } = useSidebar()
  const isCollapsed = computed(() => mobileOpen.value ? false : rawCollapsed.value)
  const showText = computed(() => mobileOpen.value ? true : rawShowText.value)

  // Restore the saved desktop width on the client (SSR rendered the default).
  onMounted(() => loadSidebarWidth())

  // Drag-to-resize the sidebar. Pointer events with capture so the drag keeps
  // tracking even when the pointer leaves the thin handle; body user-select is
  // suppressed so dragging doesn't select text. In RTL the sidebar sits on the
  // right, so a rightward drag should shrink it — hence delta = -dx.
  const onHandlePointerDown = (e: PointerEvent) => {
    if (isCollapsed.value || mobileOpen.value) return
    e.preventDefault()
    const handle = e.currentTarget as HTMLElement
    const startX = e.clientX
    const startW = sidebarWidth.value
    const rtl = typeof document !== 'undefined' && document.documentElement.dir === 'rtl'
    isResizingSidebar.value = true
    try { handle.setPointerCapture(e.pointerId) } catch {}
    document.body.style.userSelect = 'none'

    const onMove = (ev: PointerEvent) => {
      const dx = ev.clientX - startX
      setSidebarWidth(startW + (rtl ? -dx : dx))
    }
    const onUp = () => {
      isResizingSidebar.value = false
      document.body.style.userSelect = ''
      try { handle.releasePointerCapture(e.pointerId) } catch {}
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      saveSidebarWidth()
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }

  // Arrow keys nudge the width (Shift = bigger step). Flipped in RTL so that
  // "left" always means "toward the screen edge the sidebar hugs".
  const onHandleKeydown = (e: KeyboardEvent) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return
    e.preventDefault()
    const rtl = typeof document !== 'undefined' && document.documentElement.dir === 'rtl'
    const step = (e.shiftKey ? 24 : 8) * (e.key === 'ArrowRight' ? 1 : -1) * (rtl ? -1 : 1)
    setSidebarWidth(sidebarWidth.value + step)
    saveSidebarWidth()
  }

  // Mobile chrome. The report-detail page is full-height (h-dvh) and ships its
  // own ReportHeader, so we suppress the global mobile bar there to avoid a
  // double header and the extra top padding that would make it overflow.
  const isReportDetail = computed(() => /^\/reports\/[^/]+$/.test(route.path))
  // The draft page shares the report layout but has no report behind it.
  const isDraftReportRoute = computed(() => route.path === '/reports/new')
  const showMobileBar = computed(() => !isReportDetail.value)
  // Top padding for the content wrapper. Desktop only needs to clear the
  // banner; mobile also needs to clear the 48px mobile bar when it is shown.
  const contentPadClass = computed(() => {
    // The top banner is desktop-only, so mobile padding never accounts for it —
    // only the 48px mobile bar (when shown). Desktop still clears the banner.
    const sm = showTopBanner.value ? 'sm:pt-10' : 'sm:pt-0'
    const mobile = showMobileBar.value ? 'pt-12' : 'pt-0'
    return `${mobile} ${sm}`
  })
  // Close the drawer whenever the route changes (e.g. after tapping a nav item).
  watch(() => route.fullPath, () => { closeMobile() })

  // Recent reports list shown in the sidebar. The backend already orders
  // these `is_starred DESC, last_activity_at DESC`, so pinned reports come
  // first and the rest sort by most recent conversation activity.
  const recentReports = ref<any[]>([])
  const fetchRecentReports = async () => {
    try {
      // All of the user's reports, including ones inside projects — project
      // membership shows as a color-tinted icon (tooltip = project name).
      const resp = await useMyFetch('/reports', { method: 'GET', query: { filter: 'my', limit: 50, view: 'minimal' } })
      if ((resp as any).status?.value === 'success' && (resp as any).data?.value?.reports) {
        recentReports.value = (resp as any).data.value.reports
        fetchActivity(recentReports.value.map((r: any) => r.id))
      }
    } catch {}
  }
  // Live ordering: starred first, then latest activity — including activity
  // that arrived over the stream since the list was fetched, so a report
  // jumps to the top the moment its run produces something new.
  const sortedRecentReports = computed(() => sortByActivity(recentReports.value))

  // Grouped + sorted view of the rail, driven by the saved preference
  // (bow.sidebar.reports.view). Starred pin to their own group on top; date and
  // status buckets re-evaluate off the live activity stream.
  const { grouped: groupedRecentReports } = useReportGrouping(recentReports)
  const { hydrate: hydrateSidebarReportsView } = useSidebarReportsView()
  // Which group headers are collapsed — session-only UI state (not persisted),
  // keyed by the stable group key ('today', 'starred', 'running', …).
  const collapsedGroups = ref<Set<string>>(new Set())
  const toggleGroup = (key: string) => {
    const next = new Set(collapsedGroups.value)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    collapsedGroups.value = next
  }

  // Sidebar height, split down the middle. PROJECTS used to be pinned at
  // max-h-44 (176px) and shrink-0, so it held that height whether it had two
  // rows or twenty, and REPORTS lived on whatever was left — which on a short
  // window was almost nothing.
  //
  // Now the space between the nav and the footer is halved, with the half as a
  // ceiling rather than an allotment: neither list may take more than half, and
  // neither reserves a half it isn't using. Two projects and thirty reports
  // gives PROJECTS its two rows and hands the other eight to REPORTS.
  //
  // `flex-basis: 50%` resolves against the whole sidebar rather than the gap
  // between nav and footer, but both sections carry the same basis and the same
  // shrink factor, so they absorb that overflow equally and land on exactly
  // half of what is actually free. The max-height does the rest: clamping a
  // section to its content is a max violation, which the flex algorithm
  // resolves by freezing that section and giving the remainder to the other.
  //
  // Deliberately no min-height. A floor would only bind on windows under about
  // 640px, and there it pushes the footer (Admin, the account row) out of the
  // sidebar entirely. Halving already guarantees fairness — measured in Chrome,
  // a 760px window lands on three rows each with or without a floor — so the
  // floor bought nothing above 640px and broke the layout below it.
  const SIDEBAR_ROW_PX = 31.5
  const SIDEBAR_ROW_GAP_PX = 2
  const SIDEBAR_SECTION_HEADER_PX = 20.5
  const SIDEBAR_SECTION_SLACK_PX = 2

  // A row is py-1.5 (12px) around text-sm at normal leading (~19.5px), rows
  // sit 2px apart (space-y-0.5), and the uppercase header is ~20.5px. The slack
  // keeps sub-pixel rounding from summoning a scrollbar on a list that fits.
  // An empty list still renders one row — its call to action — so the minimum
  // content is one row either way.
  const sectionContentHeight = (count: number) => {
    const rows = Math.max(1, count)
    return Math.ceil(
      SIDEBAR_SECTION_HEADER_PX + rows * SIDEBAR_ROW_PX + (rows - 1) * SIDEBAR_ROW_GAP_PX
    ) + SIDEBAR_SECTION_SLACK_PX
  }

  // Dividing height between two panes assumes there is height to divide. The
  // sidebar spends ~493px on chrome — logo, New report, seven nav items, Admin,
  // the account row, the version line — before either list gets a pixel, so on
  // a short viewport there is nothing left to halve: measured in Chrome, below
  // 597px each list renders zero rows and you are left with two bare headers.
  // (main is worse here, not better — it needs 742px before a single report is
  // visible, and drops the footer off-screen below 673px.)
  //
  // So below the threshold the sidebar stops dividing and simply scrolls as one
  // column: sections take their natural height, their inner scrollers are
  // switched off, and every project and report stays reachable. That is what a
  // phone drawer is expected to do anyway. Above it, nothing changes.
  //
  // Folding is worth noting as the thing that does NOT solve this: a folded
  // section keeps its header, and the two headers are most of what eats the
  // remaining space on a small phone.
  const SIDEBAR_SCROLL_BELOW_PX = 620
  const sidebarEl = ref<HTMLElement | null>(null)
  // Assume roomy until measured so SSR and the first client render agree.
  const sidebarHeight = ref(SIDEBAR_SCROLL_BELOW_PX + 1)
  const isShortSidebar = computed(() => sidebarHeight.value < SIDEBAR_SCROLL_BELOW_PX)

  // The element's own box, not window.innerHeight: the sidebar sits below the
  // top banner when there is one, and on iOS its height changes as the address
  // bar collapses and expands mid-scroll.
  let sidebarResizeObserver: ResizeObserver | null = null
  onMounted(() => {
    if (!sidebarEl.value || typeof ResizeObserver === 'undefined') return
    sidebarResizeObserver = new ResizeObserver((entries) => {
      const h = entries[0]?.contentRect.height
      if (h) sidebarHeight.value = h
    })
    sidebarResizeObserver.observe(sidebarEl.value)
  })
  onBeforeUnmount(() => sidebarResizeObserver?.disconnect())

  // Folding a section drops it to its header and gives up its share entirely,
  // which is the deliberate way to hand the whole sidebar to the other list.
  const projectsOpen = ref(true)
  const reportsOpen = ref(true)
  const sectionStyle = (count: number, open: boolean) => {
    // Short sidebar: natural height, no ceiling — the container scrolls instead.
    if (isShortSidebar.value) return { flex: '0 0 auto', maxHeight: 'none' }
    return open
      ? { flex: '1 1 50%', maxHeight: `${sectionContentHeight(count)}px` }
      : { flex: '0 0 auto', maxHeight: 'none' }
  }
  const projectsSectionStyle = computed(() => sectionStyle(projects.value.length, projectsOpen.value))
  const reportsSectionStyle = computed(() => sectionStyle(sortedRecentReports.value.length, reportsOpen.value))
  // Keep the list fresh when the user moves between reports (titles/new reports).
  watch(() => route.path, (path) => {
    if (path === '/reports' || path.startsWith('/reports/')) fetchRecentReports()
    if (path.startsWith('/projects')) fetchProjects()
  })

  // ── Projects: create / rename / delete dialogs + per-row menu ───────────
  const projectDialogOpen = ref(false)
  const projectDialogMode = ref<'create' | 'rename'>('create')
  const projectDialogName = ref('')
  const projectDialogTarget = ref<any>(null)
  const projectDialogBusy = ref(false)
  const projectDeleteOpen = ref(false)
  const projectDeleteBusy = ref(false)
  const projectMenuOpen = ref(false)
  const projectMenuPos = ref({ x: 0, y: 0 })
  const menuProject = ref<any>(null)

  const openCreateProject = () => {
    projectDialogMode.value = 'create'
    projectDialogName.value = ''
    projectDialogTarget.value = null
    projectDialogOpen.value = true
  }
  const openRenameProject = (project: any) => {
    projectDialogMode.value = 'rename'
    projectDialogName.value = project.name
    projectDialogTarget.value = project
    projectDialogOpen.value = true
  }
  const submitProjectDialog = async () => {
    const name = projectDialogName.value.trim()
    if (!name || projectDialogBusy.value) return
    projectDialogBusy.value = true
    try {
      if (projectDialogMode.value === 'create') {
        const created: any = await createProject({ name })
        projectDialogOpen.value = false
        if (created?.id) router.push(`/projects/${created.id}`)
      } else if (projectDialogTarget.value) {
        await updateProject(projectDialogTarget.value.id, { name })
        projectDialogOpen.value = false
      }
    } catch (e: any) {
      reportToast.add({ title: t('common.error'), description: String(e?.data?.detail || e?.message || ''), color: 'red' })
    } finally {
      projectDialogBusy.value = false
    }
  }
  const projectMenuPanel = ref<HTMLElement | null>(null)
  const projectMenuAnchor = ref<HTMLElement | null>(null)
  const openProjectMenu = (e: MouseEvent, project: any) => {
    // Same ⋯ again toggles closed (the outside-press handler ignores the anchor).
    if (projectMenuOpen.value && menuProject.value?.id === project.id) { projectMenuOpen.value = false; return }
    projectMenuAnchor.value = e.currentTarget as HTMLElement | null
    menuProject.value = project
    const x = Math.min(e.clientX, (typeof window !== 'undefined' ? window.innerWidth : 9999) - 216)
    const y = Math.min(e.clientY, (typeof window !== 'undefined' ? window.innerHeight : 9999) - 140)
    projectMenuPos.value = { x: Math.max(8, x), y: Math.max(8, y) }
    projectMenuOpen.value = true
  }
  useDismissOnOutsidePress(projectMenuOpen, projectMenuPanel, projectMenuAnchor, () => { projectMenuOpen.value = false })
  const currentProjectActionsAvailable = (project: any) => !!(project?.can_manage || project?.is_owner)
  const currentProjectActions = computed(() => {
    const project = menuProject.value
    if (!project) return [] as any[]
    const actions: any[] = []
    if (project.can_manage) {
      actions.push({ label: t('projects.menu.rename'), icon: 'i-heroicons-pencil-square', click: () => openRenameProject(project) })
    }
    if (project.is_owner) {
      actions.push({ label: t('projects.menu.delete'), icon: 'i-heroicons-trash', danger: true, click: () => { projectDialogTarget.value = project; projectDeleteOpen.value = true } })
    }
    return actions
  })
  const doDeleteProject = async () => {
    const p = projectDialogTarget.value
    if (!p || projectDeleteBusy.value) return
    projectDeleteBusy.value = true
    try {
      await deleteProject(p.id)
      projectDeleteOpen.value = false
      // Contained reports were archived — refresh in case any list is stale.
      fetchRecentReports()
      if (route.path.startsWith(`/projects/${p.id}`)) router.push('/')
    } catch (e: any) {
      reportToast.add({ title: t('common.error'), description: String(e?.data?.detail || e?.message || ''), color: 'red' })
    } finally {
      projectDeleteBusy.value = false
    }
  }
  watch(() => route.path, () => { projectMenuOpen.value = false })

  // ── Move report → project modal ─────────────────────────────────────────
  const moveOpen = ref(false)
  const moveBusy = ref(false)
  const moveTargetReport = ref<any>(null)
  const openMoveToProject = (report: any) => {
    moveTargetReport.value = report
    moveOpen.value = true
    fetchProjects()
  }
  const isProjectShared = (project: any) =>
    project && (project.access === 'org' || (project.member_count || 0) > 0)
  const doMoveReport = async (projectId: string | null) => {
    const r = moveTargetReport.value
    if (!r || moveBusy.value) return
    moveBusy.value = true
    try {
      await moveReport(r.id, projectId)
      moveOpen.value = false
      // Patch in place instead of refetching: the report stays in the recent
      // list (a project doesn't remove it from "my reports") and just picks up
      // the accent strip — refetching would reorder the list under the cursor.
      const patched = applyProjectLocally(r.id, projectId ? projects.value.find((p: any) => p.id === projectId) : null)
      if (!patched) fetchRecentReports() // row not in the sidebar list yet
    } catch (e: any) {
      reportToast.add({ title: t('common.error'), description: String(e?.data?.detail || e?.message || ''), color: 'red' })
    } finally {
      moveBusy.value = false
    }
  }

  // ── Drag a report row onto a project row ────────────────────────────────
  // Same move as the menu item above, without the modal. The report keeps its
  // place in the REPORTS list; only its accent strip changes.
  const { draggingReport, startReportDrag, endReportDrag, droppedReportId } = useReportDrag()
  const dropProjectId = ref<string | null>(null)
  // A drag cancelled with Escape (or dropped anywhere else) never reaches the
  // row's drop handler, so clear the highlight off the drag ending instead.
  watch(draggingReport, (v) => { if (!v) dropProjectId.value = null })

  // Mirror a completed (or optimistic) move onto the sidebar row. `project` is
  // the target project mini, or null to drop the report back to the root.
  const applyProjectLocally = (reportId: string, project: any | null) => {
    const row = recentReports.value.find((r: any) => r.id === reportId)
    if (!row) return false
    row.project_id = project ? project.id : null
    row.project = project ? { id: project.id, name: project.name, color: project.color ?? null } : null
    return true
  }

  const onProjectDragOver = (e: DragEvent, project: any) => {
    if (!draggingReport.value) return // let file drags etc. fall through
    e.preventDefault() // required, or the browser refuses the drop
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'move'
    dropProjectId.value = project.id
  }
  const onProjectDragEnter = (project: any) => {
    if (!draggingReport.value) return
    dropProjectId.value = project.id
  }
  const onProjectDragLeave = (e: DragEvent, project: any) => {
    // Moving between the row's own children fires dragleave too; only clear
    // when the pointer actually left the row.
    const to = e.relatedTarget as Node | null
    if (to && (e.currentTarget as HTMLElement)?.contains(to)) return
    if (dropProjectId.value === project.id) dropProjectId.value = null
  }
  const onProjectDrop = async (e: DragEvent, project: any) => {
    dropProjectId.value = null
    const reportId = droppedReportId(e)
    endReportDrag()
    if (!reportId || !project?.id) return
    const row = recentReports.value.find((r: any) => r.id === reportId)
    const previous = row ? { id: row.project_id, project: row.project } : null
    if (previous && previous.id === project.id) return // already there
    applyProjectLocally(reportId, project) // optimistic: strip appears at once
    try {
      await moveReport(reportId, project.id)
      // Dragged in from a page whose rows aren't the sidebar's (e.g. /reports):
      // pull the list so the strip shows up there too.
      if (!row) fetchRecentReports()
      reportToast.add({ title: t('projects.movedTo', { name: project.name }), color: 'green' })
    } catch (err: any) {
      if (row && previous) { row.project_id = previous.id; row.project = previous.project }
      reportToast.add({ title: t('common.error'), description: String(err?.data?.detail || err?.message || ''), color: 'red' })
    }
  }

  // Live title updates: the open report page (pages/reports/[id]) dispatches
  // `report:updated` when the server streams the generated title in — seconds
  // after the prompt is sent, while the run is still going — and again after a
  // rename. Patch the matching sidebar item in place; no route change happens,
  // so the route watcher above wouldn't catch it.
  //
  // `detail.generated` marks the streamed title: only that one plays the reveal
  // (ids in `titledReportIds` get `.report-title-reveal`). A rename is the
  // user's own edit echoing back, and animating it would just look like a
  // glitch.
  const titledReportIds = ref<Set<string>>(new Set())
  const onReportUpdated = (e: Event) => {
    const detail = (e as CustomEvent).detail || {}
    const id = detail.id
    const title = detail.title
    if (!id) return
    const item = recentReports.value.find((r: any) => r.id === id)
    if (!item) {
      // Report isn't in the recent list yet (e.g. freshly created) — pull it in.
      fetchRecentReports()
      return
    }
    if (!title || item.title === title) return
    item.title = title
    if (!detail.generated) return
    const next = new Set(titledReportIds.value)
    next.add(id)
    titledReportIds.value = next
    // Clear after the animation so a later list re-render doesn't replay it.
    setTimeout(() => {
      const after = new Set(titledReportIds.value)
      after.delete(id)
      titledReportIds.value = after
    }, 1200)
  }
  onMounted(() => window.addEventListener('report:updated', onReportUpdated))
  onBeforeUnmount(() => window.removeEventListener('report:updated', onReportUpdated))

  // ── Per-report hover menu: share / rename / star / delete ──────────────
  // Rendered via Teleport (see template) so it escapes the sidebar's
  // transform + overflow clipping; positioned at the click coordinates.
  const reportToast = useToast()
  const menuReport = ref<any>(null)
  const reportMenuOpen = ref(false)
  const reportMenuPos = ref({ x: 0, y: 0 })
  const shareOpen = ref(false)
  const renameOpen = ref(false)
  const renameTitle = ref('')
  const renaming = ref(false)
  const deleteOpen = ref(false)
  const deleting = ref(false)

  // ── Full-title tooltip for truncated sidebar rows ─────────────────────
  // Only shown when the title is actually clipped (scrollWidth > clientWidth),
  // after a short delay, anchored to the row's outer edge so it reads as a
  // continuation of the clipped label rather than covering the list.
  const titleTip = ref<{ text: string; style: Record<string, string> } | null>(null)
  let titleTipTimer: ReturnType<typeof setTimeout> | null = null
  const hideTitleTip = () => {
    if (titleTipTimer) { clearTimeout(titleTipTimer); titleTipTimer = null }
    titleTip.value = null
  }
  const showTitleTip = (e: MouseEvent, text: string | null | undefined) => {
    hideTitleTip()
    const el = e.currentTarget as HTMLElement | null
    if (!el || !text || draggingReport.value) return
    if (el.scrollWidth <= el.clientWidth) return
    titleTipTimer = setTimeout(() => {
      const row = (el.closest('li') as HTMLElement | null) || el
      const r = row.getBoundingClientRect()
      const style: Record<string, string> = {
        top: `${r.top + r.height / 2}px`,
        transform: 'translateY(-50%)',
      }
      if (isRtl.value) style.right = `${window.innerWidth - r.left + 8}px`
      else style.left = `${r.right + 8}px`
      titleTip.value = { text, style }
    }, 350)
  }
  watch([reportMenuOpen, projectMenuOpen, draggingReport, () => route.fullPath], hideTitleTip)
  onBeforeUnmount(hideTitleTip)

  const reportMenuPanel = ref<HTMLElement | null>(null)
  const reportMenuAnchor = ref<HTMLElement | null>(null)
  const openReportMenu = (e: MouseEvent, report: any) => {
    // Same ⋯ again toggles closed (the outside-press handler ignores the anchor).
    if (reportMenuOpen.value && menuReport.value?.id === report.id) { reportMenuOpen.value = false; return }
    reportMenuAnchor.value = e.currentTarget as HTMLElement | null
    menuReport.value = report
    // Clamp so the 208px-wide menu never runs off the right/bottom edge.
    const x = Math.min(e.clientX, (typeof window !== 'undefined' ? window.innerWidth : 9999) - 216)
    const y = Math.min(e.clientY, (typeof window !== 'undefined' ? window.innerHeight : 9999) - 180)
    reportMenuPos.value = { x: Math.max(8, x), y: Math.max(8, y) }
    reportMenuOpen.value = true
  }
  useDismissOnOutsidePress(reportMenuOpen, reportMenuPanel, reportMenuAnchor, () => { reportMenuOpen.value = false })

  // Flat action list for the teleported menu, derived from the active report.
  const currentReportActions = computed(() => {
    const report = menuReport.value
    if (!report) return [] as any[]
    return [
      { label: t('reports.menu.share'), icon: 'i-heroicons-arrow-up-tray', click: () => openShare(report) },
      { label: t('reports.menu.rename'), icon: 'i-heroicons-pencil-square', click: () => openRename(report) },
      { label: t('projects.moveToProject'), icon: 'i-heroicons-folder-arrow-down', click: () => openMoveToProject(report) },
      {
        label: report.is_starred ? t('reports.menu.unstar') : t('reports.menu.star'),
        icon: report.is_starred ? 'i-heroicons-star-solid' : 'i-heroicons-star',
        click: () => toggleStarReport(report),
      },
      { label: t('reports.menu.delete'), icon: 'i-heroicons-trash', danger: true, click: () => openDelete(report) },
    ]
  })

  // Close the menu on scroll / resize / route change so it never floats stale.
  watch(() => route.path, () => { reportMenuOpen.value = false })

  const openShare = (report: any) => { menuReport.value = report; shareOpen.value = true }

  const openRename = (report: any) => {
    menuReport.value = report
    renameTitle.value = report.title || ''
    renameOpen.value = true
  }
  const doRename = async () => {
    const r = menuReport.value
    const title = renameTitle.value.trim()
    if (!r || !title || renaming.value) return
    renaming.value = true
    try {
      const resp: any = await useMyFetch(`/reports/${r.id}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title }),
      })
      if (resp?.error?.value) throw resp.error.value
      r.title = title
      renameOpen.value = false
    } catch (e: any) {
      reportToast.add({ title: t('common.error'), description: String(e?.data?.detail || e?.message || ''), color: 'red' })
    } finally {
      renaming.value = false
    }
  }

  const toggleStarReport = async (report: any) => {
    const next = !report.is_starred
    report.is_starred = next // optimistic
    try {
      const resp: any = await useMyFetch(`/reports/${report.id}/star`, { method: next ? 'POST' : 'DELETE' })
      if (resp?.error?.value) throw resp.error.value
      await fetchRecentReports() // server orders starred-first
    } catch (e: any) {
      report.is_starred = !next // revert
      reportToast.add({ title: t('reports.toasts.starFailed'), description: String(e?.data?.detail || e?.message || ''), color: 'red' })
    }
  }

  const noDeleteNotes = () => ({ deleted: [] as string[], losesChanges: [] as string[], othersEditing: [] as string[] })
  const deleteNotesShown = ref(noDeleteNotes())
  const openDelete = async (report: any) => {
    menuReport.value = report
    deleteNotesShown.value = noDeleteNotes()
    deleteOpen.value = true
    const notes = await dashboardsDeleteNotes([report.id])
    // A later dialog (another conversation) may have opened meanwhile.
    if (menuReport.value?.id === report.id) deleteNotesShown.value = notes
  }
  const doDelete = async () => {
    const r = menuReport.value
    if (!r || deleting.value) return
    deleting.value = true
    try {
      const resp: any = await useMyFetch(`/reports/${r.id}`, { method: 'DELETE' })
      if (resp?.error?.value) throw resp.error.value
      recentReports.value = recentReports.value.filter((x: any) => x.id !== r.id)
      deleteOpen.value = false
      if (route.path === `/reports/${r.id}`) router.push('/')
    } catch (e: any) {
      reportToast.add({ title: t('common.error'), description: String(e?.data?.detail || e?.message || ''), color: 'red' })
    } finally {
      deleting.value = false
    }
  }

  // Collapsed sidebar tooltips need to pop INTO the viewport, not out of it.
  // In LTR the sidebar is on the left so tooltips go right; in RTL the
  // sidebar is on the right so tooltips go left.
  const { locale: i18nLocale } = useI18n({ useScope: 'global' })
  const RTL_LOCALES = new Set(['he', 'ar', 'fa', 'ur'])
  const isRtl = computed<boolean>(() => RTL_LOCALES.has(i18nLocale.value))
  const tooltipPlacement = computed<'left' | 'right'>(() =>
    isRtl.value ? 'left' : 'right'
  )
  // Intercom launcher should sit on the opposite side of the sidebar so it
  // doesn't collide with it. LTR: sidebar left → launcher right (default).
  // RTL: sidebar right → launcher left.
  const intercomAlignment = computed<'left' | 'right'>(() =>
    isRtl.value ? 'left' : 'right'
  )
  
  const currentUserName = computed<string>(() => {
    const user = currentUser.value as any
    return user?.name || user?.email || 'User'
  })

  const userInitial = computed<string>(() => {
    const name = currentUserName.value
    return name.charAt(0).toUpperCase()
  })

  const userImageUrl = computed<string | null>(() => (currentUser.value as any)?.image_url || null)

  const { t, locale } = useI18n()

  // ── The member's own quota, on the version row ──────────────────────────
  // Read straight off the session summary the composable already exposes, so
  // this costs no request. Members without a quota (most of them) get nothing
  // at all — no row, no placeholder.
  const { usageQuota } = useUsageQuota()

  const QUOTA_NEAR = 75
  const QUOTA_FULL = 100

  function formatQuotaUsd(value: number): string {
    return new Intl.NumberFormat(locale.value, {
      style: 'currency',
      currency: 'USD',
      maximumFractionDigits: 2,
    }).format(Number(value) || 0)
  }

  function formatQuotaCount(value: number): string {
    return new Intl.NumberFormat(locale.value).format(Math.round(Number(value) || 0))
  }

  function formatQuotaBytes(value: number): string {
    const bytes = Number(value) || 0
    if (bytes < 1024) return `${bytes} B`
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
    if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
    return `${(bytes / 1024 / 1024 / 1024).toFixed(1)} GB`
  }

  const QUOTA_METRICS = [
    { key: 'spend', label: () => t('quotaPolicies.spendShort'), format: formatQuotaUsd },
    { key: 'tokens', label: () => t('quotaPolicies.tokensShort'), format: formatQuotaCount },
    { key: 'queries', label: () => t('quotaPolicies.queriesShort'), format: formatQuotaCount },
    { key: 'data_bytes', label: () => t('quotaPolicies.dataShort'), format: formatQuotaBytes },
  ] as const

  const myQuota = computed(() => {
    const summary: any = usageQuota.value
    if (!summary || summary.enabled !== true) return null

    // Monthly caps first, then today's (daily) caps. Daily rows carry their own
    // label so "Tokens · today" can sit right under "Tokens".
    const isCapped = (value: any) => value && value.limit !== null && value.limit !== undefined
    const capped = [
      ...QUOTA_METRICS.map(metric => ({ metric, daily: false, value: summary[metric.key] })),
      ...QUOTA_METRICS.map(metric => ({ metric, daily: true, value: summary.daily?.[metric.key] })),
    ].filter(row => isCapped(row.value))
    if (!capped.length) return null  // metered but uncapped — nothing to show a share of

    // Money leads: it is what members and their admins actually ask about.
    // Only when spend is uncapped does the metric closest to its ceiling stand
    // in, so a token-only policy still says something true.
    // A daily cap that is already full wins over everything: it is what is
    // blocking the member right now.
    const blockedToday = capped.find(row => row.daily && Number(row.value.percent ?? 0) >= QUOTA_FULL)
    const spend = blockedToday || capped.find(row => row.metric.key === 'spend' && !row.daily)
    const chosen = spend || capped.reduce((worst, row) =>
      Number(row.value.percent ?? 0) > Number(worst.value.percent ?? 0) ? row : worst
    )

    // Every capped metric, for the menu. A policy can cap any combination of
    // the four, and the one that leads the sidebar row is rarely the only one
    // a member wants to see — the data ceiling is often the one that bites.
    // Uncapped metrics stay out: there is no share to draw for them.
    const rows = capped.map((row) => {
      const rowPercent = Number(row.value.percent ?? 0)
      return {
        key: `${row.daily ? 'daily' : 'monthly'}-${row.metric.key}`,
        label: row.daily ? t('quota.todayLabel', { metric: row.metric.label() }) : row.metric.label(),
        usedLabel: row.metric.format(row.value.used ?? 0),
        limitLabel: row.metric.format(row.value.limit),
        near: rowPercent >= QUOTA_NEAR,
        blocked: rowPercent >= QUOTA_FULL,
        barWidth: `${Math.min(Math.max(rowPercent, 0), 100)}%`,
      }
    })

    const percent = Number(chosen.value.percent ?? 0)
    return {
      percent,
      rows,
      near: percent >= QUOTA_NEAR,
      blocked: percent >= QUOTA_FULL,
      barWidth: `${Math.min(Math.max(percent, 0), 100)}%`,
      // The row shows the share, not the amount: "$78" says nothing about how
      // close the ceiling is, and closeness is the only thing worth a glance.
      // Held at 100 once the ceiling is reached — "190%" invites arithmetic
      // about an overage that changes nothing, where "100%" simply reads as
      // full. The real figures are in the account menu.
      percentLabel: `${Math.min(Math.round(percent), 100)}%`,
      usedLabel: chosen.metric.format(chosen.value.used ?? 0),
      limitLabel: chosen.metric.format(chosen.value.limit),
      metricLabel: chosen.metric.label(),
    }
  })

  // When the window rolls over — the one fact the menu adds that the row
  // cannot carry.
  const myQuotaResetLabel = computed<string>(() => {
    const summary: any = usageQuota.value
    const end = summary?.window_end ? new Date(summary.window_end) : null
    if (!end || Number.isNaN(end.getTime())) return ''
    const monthly = t('quota.resetsOn', {
      date: end.toLocaleDateString(locale.value, { day: 'numeric', month: 'long' }),
    })
    const daily = summary?.daily
    const hasDailyCap = daily && QUOTA_METRICS.some(m => daily[m.key]?.limit !== null && daily[m.key]?.limit !== undefined)
    if (!hasDailyCap) return monthly
    return t('quota.resetsDailyAndMonthly', { tz: daily.timezone || 'UTC', monthly })
  })
  const userOrganizations = computed<any[]>(() => {
    return ((currentUser.value as any)?.organizations || []) as any[]
  })

  // Only multi-org users get a switcher; with one org the header stays a plain
  // link home and nothing hints that switching exists.
  const hasMultipleOrgs = computed<boolean>(() => userOrganizations.value.length > 1)

  // Instance administrators on a licensed multi-organization deployment (the
  // server decides and enforces; this only shows the entry point). They get
  // the menu even with a single organization, or nobody could add the second.
  const canCreateOrganization = computed<boolean>(() => (currentUser.value as any)?.can_create_organization === true)
  const showOrganizationMenu = computed<boolean>(() => hasMultipleOrgs.value || canCreateOrganization.value)
  const showCreateOrganizationModal = ref(false)

  const organizationDropdownItems = computed(() => {
    // whoami returns the orgs unordered (no ORDER BY on the membership join), so
    // sort here — otherwise the rows of a primary header control can reshuffle
    // between page loads.
    const orgs = [...userOrganizations.value].sort((a: any, b: any) =>
      String(a?.name || '').localeCompare(String(b?.name || ''))
    )
    return [
      [{
        label: t('nav.home'),
        icon: 'i-heroicons-home',
        click: () => router.push('/'),
      }],
      orgs.map((org: any) => ({
        label: org.name,
        // Falls back to the generic glyph so rows without a custom org icon
        // still line up with the ones that have one.
        iconUrl: org.icon_url || null,
        icon: 'i-heroicons-building-office-2',
        // Not `active`: the dropdown's item slot scope already exposes an
        // `active` of its own (HeadlessUI's hover state).
        isCurrent: org.id === organization.value?.id,
        disabled: org.id === organization.value?.id,
        click: () => setOrganization(org.id),
      })),
      ...(canCreateOrganization.value ? [[{
        label: t('nav.createOrganization'),
        icon: 'i-heroicons-plus',
        testId: 'create-organization-menu-item',
        click: () => { showCreateOrganizationModal.value = true },
      }]] : []),
    ]
  })

  const userDropdownItems = computed(() => {
    const groups: any[] = []
    groups.push([{
      label: t('profile.menuItem'),
      icon: 'heroicons-user-circle',
      click: () => { showProfileModal.value = true }
    }])

    // Documentation + MCP Server + GitHub moved out of the main sidebar into this menu.
    const resources: any[] = [{
      label: t('changelog.menuItem'),
      icon: 'heroicons-document-text',
      click: () => { showChangelogModal.value = true }
    }, {
      label: t('nav.documentation'),
      icon: 'heroicons-book-open',
      click: () => { window.open('https://docs.bow.ai', '_blank', 'noopener') }
    }]
    if (isMcpEnabled.value && useCan('manage_settings')) {
      resources.push({
        label: t('nav.mcpServer'),
        iconComponent: markRaw(McpIcon),
        click: () => { showMcpModal.value = true }
      })
    }
    resources.push({
      label: t('nav.starOnGithub'),
      iconComponent: markRaw(GithubIcon),
      click: () => { window.open('https://github.com/bagofwords1/bagofwords', '_blank', 'noopener') }
    })
    groups.push(resources)

    // The org switcher lives in the workspace header now — keeping a copy here
    // would give multi-org users two of them.
    groups.push([{
      label: t('auth.logout'),
      icon: 'heroicons-arrow-left',
      click: signOff
    }])

    // Last, under the actions: the usage detail opens with the menu rather
    // than on a hover of its own — one gesture, one surface. It is a readout,
    // so it sits below everything there is to do, and the menu opens upwards,
    // which leaves it resting against the bar it explains. Disabled so it
    // never reads as something to click.
    if (myQuota.value) {
      // The class undoes Nuxt UI's disabled look (opacity-50, not-allowed
      // cursor), which would wash out the red/amber rows of a readout.
      groups.push([{ kind: 'quota', label: '', disabled: true, class: 'opacity-100 cursor-default' }])
    }
    return groups
  })

  const isAdmin = computed<boolean>(() => useCan('full_admin_access'))
 
  if (environment === 'production' && intercom?.enabled) {
    const hideLauncher = computed<boolean>(() => isExcel.value || isMobile.value)
    $intercom.boot({
      hide_default_launcher: hideLauncher.value,
      alignment: intercomAlignment.value
    })
    watch([currentUser, organization], ([user, org]) => {
      if (user && org) {
        $intercom.update({
          user_id: (user as any).id,
          name: (user as any)?.name,
          email: (user as any)?.email,
          version: version,
          environment: environment,
          app_url: app_url,
          hide_default_launcher: hideLauncher.value,
          alignment: intercomAlignment.value,
          company: {
            company_id: org.id,
            name: org.name
          }
        })
      }
    }, { immediate: true })
    watch(intercomAlignment, (alignment) => {
      $intercom.update({ alignment })
    })
    watch(hideLauncher, (hide) => {
      $intercom.update({ hide_default_launcher: hide })
    })
  }

// "New report" opens a draft page — no row is written until the user actually
// sends a prompt, at which point PromptBoxV2 creates the report and navigates
// to it. Inside a project the folder rides along in the query string, since a
// draft has no report to carry a project_id on (see useNewReportProjectContext,
// which reads both). Agents are resolved by the draft page the same way this
// used to build its payload: the project's defaults inside one, the pinned
// AgentSelector scope outside.
const createNewReport = () => {
  const query = activeProjectId.value ? { project: activeProjectId.value } : undefined
  return router.push({ path: '/reports/new', query })
}

  // Always leave the app, even when the logout call fails. Logging out bumps
  // the user's session epoch server-side, so every other tab/device holding the
  // old token gets a 401 from /auth/jwt/logout; nuxt-auth's signOut has already
  // cleared the local token by then and throws before redirecting, which left
  // the page sitting there half signed out until a manual refresh.
  async function signOff() {
    try {
      await signOut({ redirect: false })
    } catch {
      // The session is already gone on the server; nothing left to revoke.
    } finally {
      window.location.href = '/users/sign-in'
    }
  }

  </script>

<style scoped>
/* Sidebar scrollers (PROJECTS, REPORTS, and the whole column on short
   windows). Unstyled, Windows draws its classic ~17px scrollbar with arrow
   buttons, which dwarfs the 240px rail. Thin, low-contrast thumb on a
   transparent track instead — close to the macOS overlay look. Both
   properties are not inherited, hence the class on each scroller. */
.sidebar-scroll {
  scrollbar-width: thin;
  scrollbar-color: rgb(209 213 219) transparent; /* gray-300 */
}
.dark .sidebar-scroll {
  scrollbar-color: rgb(var(--color-gray-700, 55 65 81)) transparent; /* gray-700 */
}

/* Reveal the report title when the server-generated one streams in over the
   "untitled report" placeholder (see onReportUpdated). Two passes: the text
   rises out of a slight blur, and a single light sheen runs across it so the
   eye catches the row even when the sidebar isn't where the user is looking.
   The sheen is painted through background-clip, so it leaves no layout trace
   once the class is dropped. */
@keyframes report-title-reveal {
  0% { opacity: 0; transform: translateY(-3px); filter: blur(2px); }
  55% { opacity: 1; filter: blur(0); }
  100% { opacity: 1; transform: none; filter: none; }
}
@keyframes report-title-sheen {
  from { background-position: 180% 0; }
  to { background-position: -80% 0; }
}
.report-title-reveal {
  background-image: linear-gradient(
    100deg,
    currentColor 0%,
    currentColor 38%,
    rgb(59 130 246) 50%,
    currentColor 62%,
    currentColor 100%
  );
  background-size: 250% 100%;
  background-clip: text;
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  animation:
    report-title-reveal 0.5s cubic-bezier(0.22, 1, 0.36, 1),
    report-title-sheen 1s ease-out 0.1s;
}
@media (prefers-reduced-motion: reduce) {
  /* No motion, and no transparent fill — the text must stay readable. */
  .report-title-reveal {
    animation: none;
    background-image: none;
    -webkit-text-fill-color: currentColor;
  }
}

/* Sidebar swap between the app nav and the admin console. Both panes animate
   at once: the leaving one is lifted out of flow so the entering one takes its
   place without a layout jump. Forward = into the console (old pane exits
   toward the start edge, new one arrives from the end); back reverses it.
   Directions flip under RTL. Reduced motion is handled globally (tokens.css). */
.navswap-forward-enter-active,
.navswap-back-enter-active {
  transition: opacity 200ms cubic-bezier(0.2, 0, 0, 1), transform 200ms cubic-bezier(0.2, 0, 0, 1);
}
.navswap-forward-leave-active,
.navswap-back-leave-active {
  position: absolute;
  top: 0;
  inset-inline: 0;
  transition: opacity 140ms ease-in, transform 160ms cubic-bezier(0.4, 0, 1, 1);
  pointer-events: none;
}
.navswap-forward-enter-from { opacity: 0; transform: translateX(14px); }
.navswap-forward-leave-to   { opacity: 0; transform: translateX(-14px); }
.navswap-back-enter-from    { opacity: 0; transform: translateX(-14px); }
.navswap-back-leave-to      { opacity: 0; transform: translateX(14px); }
[dir="rtl"] .navswap-forward-enter-from { transform: translateX(-14px); }
[dir="rtl"] .navswap-forward-leave-to   { transform: translateX(14px); }
[dir="rtl"] .navswap-back-enter-from    { transform: translateX(14px); }
[dir="rtl"] .navswap-back-leave-to      { transform: translateX(-14px); }

/* Resizable sidebar (desktop, expanded). The width lives in the --sidebar-w
   custom property set inline on the layout root; the aside reads it for its
   width and the content wrapper for its start margin, so the two move together.
   Guarded to sm+ so the mobile drawer (w-72 / w-60) is untouched, and only the
   expanded state carries these classes — collapsed keeps the fixed w-14 rail. */
@media (min-width: 640px) {
  .sidebar-resizable {
    width: var(--sidebar-w, 240px);
  }
  .content-offset-resizable {
    margin-inline-start: var(--sidebar-w, 240px);
  }
}
</style>
