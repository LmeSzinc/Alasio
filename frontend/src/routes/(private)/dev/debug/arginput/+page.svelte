<script lang="ts">
  // !!![svelte-drop-dev-page]!!!
  import ArgCardList from "$lib/components/arg/ArgCardList.svelte";
  import type { ArgData, CardData, InfoData } from "$lib/components/arg/utils.svelte";
  import { ScrollAreaOnBackground } from "$lib/components/ui/scroll-area";

  // --- Mock helpers ---

  /**
   * Build an arg of the mock config. Which arginput component renders an arg is
   * decided by `dt` (see $lib/components/arg/Arg.svelte), so every card below
   * groups the args handled by one component.
   */
  function arg(group: string, argName: string, dt: string, value: any, extra: Record<string, any> = {}): ArgData {
    return { task: "ArgInput", group, arg: argName, dt, value, ...extra };
  }

  /**
   * Display groups of a filter-order-group or filter-order-select-group mock.
   * The backend sends the flattened members as "option" as well, the mock
   * derives it so the card data has the same shape as a generated payload.
   */
  function groups(option_group: Record<string, string[]>) {
    return { option: Object.values(option_group).flat(), option_group };
  }

  function info(group: string, name: string, help?: string): InfoData {
    return { group, arg: "_info", card: `card-${group}`, name, help };
  }

  function makeCard(infoData: InfoData, groups: Record<string, Record<string, ArgData>> = {}): CardData {
    // Object spread of an index-signature type does not propagate the index
    // signature, so cast the literal to CardData (comparable in either direction).
    return { _info: infoData, ...groups } as CardData;
  }

  /**
   * Enable can't be displayed as a card body row: it is rendered as the card
   * badge with `NextRun` below it (see $lib/components/arg/CardEnable.svelte),
   * so a card needs a `Scheduler` group to show them.
   */
  function schedulerCard(card: string, name: string, help: string, enable: boolean): CardData {
    return makeCard(
      { group: "Scheduler", arg: "_info", card, name, help },
      {
        Scheduler: {
          Enable: arg("Scheduler", "Enable", "enable", enable, {
            // Same shape as a real config: dt=enable gets 'true' / 'false' options
            // and i18n labels injected by the backend
            option: ["true", "false"],
            option_i18n: { true: "ENABLED", false: "DISABLED" },
          }),
          NextRun: arg("Scheduler", "NextRun", "datetime", "2026-01-02T03:04:05Z"),
        },
      },
    );
  }

  /**
   * A card of the advanced settings demo. `Tuning` holds nothing but advanced
   * args, so the whole group (with its separator) stays out of the card until
   * the cog of the card header is opened, while `Basic` keeps a row of its own
   * and an advanced row that a changed value brings on screen.
   *
   * `withScheduler` adds the Scheduler group of a real config, which puts the
   * Enable badge right of the card title: the cog sits beside it, and without a
   * scheduler it sits alone in the same header row.
   */
  function advancedCard(card: string, name: string, help: string, withScheduler: boolean): CardData {
    const scheduler: Record<string, Record<string, ArgData>> = withScheduler
      ? {
          Scheduler: {
            Enable: arg("Scheduler", "Enable", "enable", true, {
              option: ["true", "false"],
              option_i18n: { true: "ENABLED", false: "DISABLED" },
            }),
            NextRun: arg("Scheduler", "NextRun", "datetime", "2026-01-02T03:04:05Z"),
            // A scheduler arg behind the toggle as well, so both kinds of row
            // can be checked in one card
            Delay: arg("Scheduler", "Delay", "input-int", 15, {
              name: "scheduler arg (advanced)",
              help: "The scheduler args other than Enable and NextRun are hidden and shown by the same toggle",
              advanced: 1,
              default: 15,
            }),
          },
        }
      : {};

    return makeCard(
      { group: "Basic", arg: "_info", card, name, help },
      {
        ...scheduler,
        Basic: {
          Mode: arg("Basic", "Mode", "select", "normal", {
            name: "select (always shown)",
            option: ["normal", "hard"],
            // A folded help is expanded by the toggle as well: while the advanced
            // settings are closed this row keeps its question mark
            fold_help: true,
            help: "Folded help: the question mark expands it, and so does opening the advanced settings",
          }),
          Threshold: arg("Basic", "Threshold", "input-int", 3, {
            // The backend sends the default of an advanced row, the mock data
            // spells it out: a value equal to it keeps the row behind the toggle
            name: "input-int (advanced)",
            help: "Edit the value and the row appears even while the advanced settings are closed, reset to hide it again",
            advanced: 1,
            default: 3,
          }),
        },
        Tuning: {
          Retry: arg("Tuning", "Retry", "input-int", 3, {
            name: "input-int (advanced)",
            advanced: 1,
            default: 3,
          }),
          Timeout: arg("Tuning", "Timeout", "input-float", 0.85, {
            name: "input-float (advanced)",
            // The advanced settings reveal this row and its folded help in one
            // gesture; its own question mark stays to fold the help alone
            fold_help: true,
            help: "This group holds advanced args only, so it and its separator are gone while the toggle is closed",
            advanced: 1,
            default: 0.85,
          }),
        },
      },
    );
  }

  // --- Mock data: one card per arginput component ---
  const mockData: Record<string, CardData> = {
    // dt=input / input-line / input-int / input-float / datetime all render as Input.svelte
    Input: makeCard(info("Input", "Input", "dt=input · input-line · input-int · input-float · datetime"), {
      Input: {
        Text: arg("Input", "Text", "input", "text value", { name: "input" }),
        // The box of dt=textarea on a single line: the value is edited by an
        // <input>, a newline can not be typed and never breaks the line
        Line: arg("Input", "Line", "input-line", "single line value", {
          name: "input-line",
          help: "Textarea-like box, one line: the backend gives it the vertical layout",
          layout: "vert",
        }),
        // range makes the validation error state reachable without editing data
        Integer: arg("Input", "Integer", "input-int", 128, { name: "input-int", ge: 0, le: 1000 }),
        Float: arg("Input", "Float", "input-float", 0.85, { name: "input-float" }),
        Datetime: arg("Input", "Datetime", "datetime", "2026-01-02T03:04:05Z", {
          name: "datetime",
          help: "Datetime is displayed in local time, the UTC offset shows on focus",
        }),
      },
    }),
    // dt=input-*-optional: a base input gated by the enable flag of the value.
    // The switch sits in the field next to the text and shares its underline
    // and its focus ring; the inner input keeps its value and stays editable
    // while the arg is disabled (see OptionalToggle and OptionalInput).
    Optional: makeCard(
      info("Optional", "Optional", "dt=input*-optional · switch and text share one underline and one focus ring"),
      {
        Optional: {
          Enabled: arg(
            "Optional",
            "Enabled",
            "input-int-optional",
            { enable: true, value: 30 },
            {
              name: "input-int-optional (enabled)",
              help: "Enabled: the switch and the text share the theme underline, focus the text to see the ring around both",
              ge: 0,
              le: 999,
            },
          ),
          Disabled: arg(
            "Optional",
            "Disabled",
            "input-int-optional",
            { enable: false, value: 30 },
            {
              name: "input-int-optional (disabled)",
              help: "Disabled keeps the value; hover or focus the field to see its gray underline",
              ge: 0,
              le: 999,
            },
          ),
          Text: arg(
            "Optional",
            "Text",
            "input-optional",
            { enable: false, value: "free text" },
            {
              name: "input-optional",
              help: "Text switch: the inner input is a dt=input row",
            },
          ),
          Float: arg(
            "Optional",
            "Float",
            "input-float-optional",
            { enable: true, value: 0.25 },
            {
              name: "input-float-optional",
              ge: 0,
              le: 1,
            },
          ),
          Filter: arg(
            "Optional",
            "Filter",
            "input-line-optional",
            { enable: false, value: "S9-E-315" },
            {
              name: "input-line-optional",
              help: "The backend gives it the vertical layout, the box of dt=input-line wraps the switch and the text",
              layout: "vert",
            },
          ),
          Plain: arg("Optional", "Plain", "input", "plain row", {
            name: "input (plain row: the inputs line up with the optional rows)",
          }),
        },
      },
    ),
    // dt=select shows option_i18n labels, options can be any literal type
    Select: makeCard(
      info("Select", "Select", "dt=select · dt=secondary-select · compact variants · labels from option_i18n"),
      {
        Select: {
          Str: arg("Select", "Str", "select", "auto", {
            name: "select",
            option: ["auto", "manual", "disabled"],
            option_i18n: { auto: "Auto", manual: "Manual", disabled: "Disabled" },
          }),
          Int: arg("Select", "Int", "select", 1, { name: "select (int)", option: [1, 2, 3] }),
          // The popup is one column wide: width is the popup width relative to
          // the trigger, 1 (the default) keeps it at the trigger width
          Wide: arg("Select", "Wide", "select", "auto", {
            name: "select (width 2)",
            option: ["auto", "manual", "disabled"],
            option_i18n: { auto: "Auto", manual: "Manual", disabled: "Disabled" },
            width: 2,
          }),
          // dt=secondary-select splits the options into groups: the left column
          // is a navigation aid (it is not stored), only an option commits
          Chapter: arg("Select", "Chapter", "secondary-select", "2-3", {
            name: "secondary-select",
            option_group: {
              chapter1: ["1-1", "1-2", "1-3"],
              chapter2: ["2-1", "2-2", "2-3"],
              chapter3: ["3-1", "3-2", "3-3"],
              chapter4: ["4-1", "4-2", "4-3"],
              // A group name longer than the column, to check the truncation
              chapter_extra: ["5-1", "5-2", "5-3"],
            },
            // Group labels come from option_i18n as well, options fall back to
            // their own value when no translation is given
            option_i18n: {
              chapter1: "Chapter 1",
              chapter2: "Chapter 2",
              chapter3: "Chapter 3",
              chapter4: "Chapter 4",
              chapter_extra: "Chapter Extra Long Name",
            },
          }),
          // dt=select-compact only picks the input: one option is static, more
          // options keep the normal select
          SelectCompactSingle: arg("Select", "SelectCompactSingle", "select-compact", "auto", {
            name: "select-compact (single)",
            option: ["auto"],
            option_i18n: { auto: "Auto" },
          }),
          SelectCompactMulti: arg("Select", "SelectCompactMulti", "select-compact", "auto", {
            name: "select-compact (multi)",
            option: ["auto", "manual", "disabled"],
            option_i18n: { auto: "Auto", manual: "Manual", disabled: "Disabled" },
          }),
          // dt=secondary-select-compact: one option in total is static, a single
          // group becomes a plain select with the group name as its heading,
          // several groups keep the two column secondary select. The group is
          // the activity date, option_i18n translates it to the activity name.
          SecondaryCompactSingle: arg("Select", "SecondaryCompactSingle", "secondary-select-compact", "20261221_d3", {
            name: "secondary-select-compact (single)",
            option_group: { "20261221": ["20261221_d3"] },
            option_i18n: { "20261221": "2026-12-21 活动", "20261221_d3": "D3" },
          }),
          SecondaryCompactOneGroup: arg(
            "Select",
            "SecondaryCompactOneGroup",
            "secondary-select-compact",
            "20261221_d3",
            {
              name: "secondary-select-compact (one group)",
              option_group: {
                "20261221": ["20261221_d1", "20261221_d2", "20261221_d3", "20261221_sp"],
              },
              option_i18n: {
                "20261221": "2026-12-21 活动",
                "20261221_d1": "D1",
                "20261221_d2": "D2",
                "20261221_d3": "D3",
                "20261221_sp": "SP",
              },
            },
          ),
          SecondaryCompactMultiGroup: arg(
            "Select",
            "SecondaryCompactMultiGroup",
            "secondary-select-compact",
            "20261221_d3",
            {
              name: "secondary-select-compact (multi group)",
              option_group: {
                "20261221": ["20261221_d1", "20261221_d2", "20261221_d3", "20261221_sp"],
                "20250520": ["20250520_d1", "20250520_d2", "20250520_d3", "20250520_sp"],
              },
              option_i18n: {
                "20261221": "2026-12-21 活动",
                "20250520": "2025-05-20 活动",
                "20261221_d1": "D1",
                "20261221_d2": "D2",
                "20261221_d3": "D3",
                "20261221_sp": "SP",
                "20250520_d1": "D1",
                "20250520_d2": "D2",
                "20250520_d3": "D3",
                "20250520_sp": "SP",
              },
            },
          ),
          // An empty group is not dropped and counts as a group: this stays a
          // two column secondary select with the empty group in the left column
          SecondaryCompactEmptyGroup: arg(
            "Select",
            "SecondaryCompactEmptyGroup",
            "secondary-select-compact",
            "20261221_d2",
            {
              name: "secondary-select-compact (empty group)",
              option_group: {
                "20261221": ["20261221_d1", "20261221_d2"],
                "20250520": [],
              },
              option_i18n: {
                "20261221": "2026-12-21 活动",
                "20250520": "2025-05-20 活动",
                "20261221_d1": "D1",
                "20261221_d2": "D2",
              },
            },
          ),
        },
      },
    ),
    CheckboxStatic: makeCard(info("CheckboxStatic", "Checkbox & Static", "dt=checkbox on/off · dt=static read-only"), {
      CheckboxStatic: {
        On: arg("CheckboxStatic", "On", "checkbox", true, { name: "checkbox (on)" }),
        Off: arg("CheckboxStatic", "Off", "checkbox", false, { name: "checkbox (off)" }),
        Static: arg("CheckboxStatic", "Static", "static", "static value", {
          // dt=static gets its single allowed value as option from the backend
          option: ["static value"],
          name: "static",
        }),
      },
    }),
    // dt=textarea is displayed in vertical layout, as the backend sets `layout: vert`
    Textarea: makeCard(info("Textarea", "Textarea", "dt=textarea · vertical layout"), {
      Textarea: {
        Text: arg("Textarea", "Text", "textarea", "multi\nline\ntext", {
          name: "textarea",
          help: "Vertical layout: name, help, then input",
          layout: "vert",
        }),
      },
    }),
    // dt=filter-order shows the order as pills, the edit button of the title row
    // opens the transfer-style dialog (see doc/2026-10-03_filter-order.md)
    // Three ordered filter datatypes, one group each: a normal value and an
    // edge case. The edge case always carries the three things the views have
    // to survive: an entry outside the definition (red triangle), a repeated
    // entry (amber copy mark, saving blocked), and a name long enough to
    // truncate.
    FilterOrder: makeCard(
      info("FilterOrder", "Filter Order", "dt=filter-order / -select / -pair / -group · pills + transfer-style editor"),
      {
        FilterOrder: {
          Order: arg("FilterOrder", "Order", "filter-order", ["Fleet-1", "Fleet-2", "Submarine"], {
            name: "filter-order",
            help: "Order from high to low priority, e.g. the sortie order of fleets",
            option: ["Fleet-1", "Fleet-2", "Fleet-3", "Fleet-4", "Submarine", "CallSubmarine"],
            // Demo of the option_i18n labels (real data is generated by the backend)
            option_i18n: { CallSubmarine: "Call Submarine" },
            // The backend sets `layout: vert` for filter-order
            layout: "vert",
          }),
          // A long value with a repeated entry (Fleet-1) and two entries that are
          // not in `option` anymore: the pills truncate at five lines and mark
          // both kinds of problem, the editor keeps every row so it can be fixed
          OrderEdge: arg(
            "FilterOrder",
            "OrderEdge",
            "filter-order",
            [
              "Fleet-2",
              "Unknown-1",
              "Fleet-6",
              "RemovedItem",
              "Fleet-1",
              "Fleet-4",
              "Fleet-5",
              "Submarine",
              "Fleet-1",
              "CallSubmarine",
              "ActionPoint",
              "PurpleCoins",
              "Oil",
              "Book",
              "Fragment",
              "GearDesignPlanT3",
              "GearDesignPlanT2",
              "GearDesignPlanT1",
              "OrdnanceTestingReportT3",
              "OrdnanceTestingReportT2",
              "OrdnanceTestingReportT1",
              "PlateRandomT4",
              "PlateRandomT3",
              "PlateRandomT2",
              "PlateRandomT1",
              "DevelopmentMaterialT3",
              "DevelopmentMaterialT2",
              "DevelopmentMaterialT1",
              "LoggerAbyssal",
              "LoggerAbyssalT5",
              "LoggerObscure",
            ],
            {
              name: "filter-order (edge)",
              help: "31 entries: Fleet-1 repeats, Unknown-1 and RemovedItem are not in option, the last names are long",
              option: [
                "Fleet-1",
                "Fleet-2",
                "Fleet-3",
                "Fleet-4",
                "Fleet-5",
                "Fleet-6",
                "Submarine",
                "CallSubmarine",
                "ActionPoint",
                "PurpleCoins",
                "Oil",
                "Coin",
                "Book",
                "Fragment",
                "GearDesignPlanT3",
                "GearDesignPlanT2",
                "GearDesignPlanT1",
                "OrdnanceTestingReportT3",
                "OrdnanceTestingReportT2",
                "OrdnanceTestingReportT1",
                "PlateRandomT4",
                "PlateRandomT3",
                "PlateRandomT2",
                "PlateRandomT1",
                "DevelopmentMaterialT3",
                "DevelopmentMaterialT2",
                "DevelopmentMaterialT1",
                "LoggerAbyssal",
                "LoggerAbyssalT5",
                "LoggerObscure",
              ],
              layout: "vert",
            },
          ),
        },
        FilterOrderItem: {
          // dt=filter-order-select: every primary item of the value carries one of
          // its own options as "item-option", the primary item is used once
          Item: arg("FilterOrder", "Item", "filter-order-select", ["PlateT4-gun", "BookT3-red", "Chip"], {
            name: "filter-order-select",
            help: "PlateT4 and BookT3 pick a type, Chip has none; the editor changes it in place",
            option: ["PlateT4", "BookT3", "Chip", "PR"],
            option_dict: {
              PlateT4: ["gun", "general", "torpedo", "antiair", "plane"],
              BookT3: ["red", "blue", "yellow"],
            },
            layout: "vert",
          }),
          // A primary item that is not in `option` anymore (Gone, RemovedItem), a
          // secondary option that was removed (BookT2-gold), plain items that
          // never had one (Chip, CatT3), the pair PlateT4-gun repeated, and long
          // names on both levels
          ItemEdge: arg(
            "FilterOrder",
            "ItemEdge",
            "filter-order-select",
            [
              "PlateT4-gun",
              "BookT3-red",
              "Gone-gun",
              "BookT2-gold",
              "PR-neptune",
              "Chip",
              "CatT3",
              "RemovedItem",
              "Retrofit-cl",
              "FoodT6",
              "FoodT5",
              "CatT2",
              "BoxT4",
              "Legacy-alpha",
              "PlateT4-gun",
              "GearDesignPlanT3-OrdnanceTestingReportT3",
              "GearDesignPlanT3-DevelopmentMaterialT3",
              "OrdnanceTestingReportT2-OrdnanceTestingReportT1",
              "Short-cl",
              "BookT3-blue",
              "BookT2-red",
            ],
            {
              name: "filter-order-select (edge)",
              help: "PlateT4-gun repeats, Gone and RemovedItem are not in option, BookT2-gold is not declared, the last names are long",
              option: [
                "PlateT4",
                "BookT3",
                "BookT2",
                "PR",
                "CatT3",
                "Chip",
                "Retrofit",
                "FoodT6",
                "FoodT5",
                "CatT2",
                "BoxT4",
                "GearDesignPlanT3",
                "OrdnanceTestingReportT2",
                "Short",
              ],
              option_dict: {
                PlateT4: ["gun", "general", "torpedo", "antiair", "plane"],
                BookT3: ["red", "blue", "yellow"],
                BookT2: ["red", "blue", "yellow"],
                PR: ["neptune", "monarch", "seattle", "georgia"],
                Retrofit: ["dd", "cl", "bb", "cv"],
                GearDesignPlanT3: ["OrdnanceTestingReportT3", "DevelopmentMaterialT3", "cl"],
                OrdnanceTestingReportT2: ["OrdnanceTestingReportT1", "DevelopmentMaterialT2", "dd"],
                Short: ["cl", "dd", "bb", "cv"],
              },
              layout: "vert",
            },
          ),
        },
        FilterOrderSelectGroup: {
          // dt=filter-order-select-group: same value as filter-order-select
          // ("item-option", a primary item is used once), the unused column is
          // grouped by "option_group"; the group names never enter the value
          SelectGroup: arg(
            "FilterOrder",
            "SelectGroup",
            "filter-order-select-group",
            ["PlateT4-gun", "BookT3-red", "Chip"],
            {
              name: "filter-order-select-group",
              help: "The unused column is grouped by option_group; Chip has no secondary options",
              ...groups({
                Equipment: ["PlateT4", "PR"],
                Books: ["BookT3", "CatT3"],
                Other: ["Chip", "FoodT6"],
              }),
              option_dict: {
                PlateT4: ["gun", "general", "torpedo", "antiair", "plane"],
                PR: ["neptune", "monarch", "seattle", "georgia"],
                BookT3: ["red", "blue", "yellow"],
              },
              layout: "vert",
            },
          ),
          // Several groups with long group names, a primary that is not in the
          // definition anymore (Gone-gun), an undeclared secondary
          // (BookT2-gold), a plain item (Chip) and a long name on both levels
          SelectGroupEdge: arg(
            "FilterOrder",
            "SelectGroupEdge",
            "filter-order-select-group",
            [
              "PlateT4-gun",
              "Gone-gun",
              "BookT2-gold",
              "Chip",
              "PR-neptune",
              "GearDesignPlanT3-OrdnanceTestingReportT3",
            ],
            {
              name: "filter-order-select-group (edge)",
              help: "Gone is not in option_group, BookT2-gold is not declared, Chip has no secondary options, the group names are long",
              ...groups({
                "Equipment / Parts": ["PlateT4", "PR", "GearDesignPlanT3"],
                "Books / Consumables": ["BookT3", "BookT2", "CatT3"],
                Other: ["Chip", "FoodT6"],
              }),
              option_dict: {
                PlateT4: ["gun", "general", "torpedo", "antiair", "plane"],
                PR: ["neptune", "monarch", "seattle", "georgia"],
                BookT3: ["red", "blue", "yellow"],
                BookT2: ["red", "blue", "yellow"],
                GearDesignPlanT3: ["OrdnanceTestingReportT3", "DevelopmentMaterialT3"],
              },
              layout: "vert",
            },
          ),
        },
        FilterOrderPair: {
          // dt=filter-order-pair: the whole "item-option" is the identity, so
          // several types of one item may be selected at once. The unused column
          // groups the unselected pairs under their item, the optionCommand are its last
          // group. ExtraDrill is fully selected, so its header stays at 0/3 with
          // no row under it
          Pair: arg(
            "FilterOrder",
            "Pair",
            "filter-order-pair",
            [
              "UrgentCube-1:30",
              "UrgentCube-3",
              "ExtraCube-0:30",
              "ExtraDrill-1",
              "ExtraDrill-2",
              "ExtraDrill-2:40",
              "BookT3-red",
              "Major",
              "shortest",
            ],
            {
              name: "filter-order-pair",
              help: "Several types of one item coexist; ExtraDrill is fully selected and keeps its 0/3 header",
              option: ["UrgentCube", "ExtraCube", "ExtraDrill", "BookT3", "Major", "DailyChip"],
              option_dict: {
                UrgentCube: ["1:30", "1:45", "3", "6"],
                ExtraCube: ["0:30", "1:30", "3"],
                ExtraDrill: ["1", "2", "2:40"],
                BookT3: ["red", "yellow", "blue"],
              },
              option_command: ["shortest"],
              layout: "vert",
            },
          ),
          // The pair UrgentCube-1:30 repeated, Gone-1:30 outside the definition,
          // an undeclared command (reset) and long names on both levels; shortest
          // is declared, so it stays a legal entry next to them
          PairEdge: arg(
            "FilterOrder",
            "PairEdge",
            "filter-order-pair",
            [
              "UrgentCube-1:30",
              "UrgentCube-1:30",
              "Gone-1:30",
              "Major",
              "shortest",
              "reset",
              "BookT3-yellow",
              "GearDesignPlanT3-OrdnanceTestingReportT3",
              "ExtraCube-1:30",
              "ExtraCube-1:30",
              "GearDesignPlanT3-DevelopmentMaterialT3",
            ],
            {
              name: "filter-order-pair (edge)",
              help: "UrgentCube-1:30 and ExtraCube-1:30 repeat, Gone-1:30 is not in option, reset is not a declared command, the last names are long",
              option: ["UrgentCube", "ExtraCube", "BookT3", "Major", "GearDesignPlanT3", "DailyChip"],
              option_dict: {
                UrgentCube: ["1:30", "1:45", "3"],
                ExtraCube: ["0:30", "1:30"],
                BookT3: ["red", "yellow", "blue"],
                GearDesignPlanT3: ["OrdnanceTestingReportT3", "DevelopmentMaterialT3", "cl"],
              },
              option_command: ["shortest"],
              layout: "vert",
            },
          ),
        },
        FilterOrderGroup: {
          // dt=filter-order-group: the value is the option itself ("RedT4", not
          // "BookT4-red"), the display groups come from "option_group" and the
          // options are unique across groups so a stored option maps back to
          // one group. The unused column groups the unselected options under
          // their display group, the optionCommand are its last group. BookT4
          // is fully selected, so its header stays at 0/4 with no row under it
          Group: arg(
            "FilterOrder",
            "Group",
            "filter-order-group",
            ["SameT4", "RedT4", "BlueT4", "YellowT4", "SameT3", "BlueT2", "Major", "first"],
            {
              name: "filter-order-group",
              help: "Options are unique across groups and stored as themselves; BookT4 is fully selected and keeps its 0/4 header",
              ...groups({
                BookT4: ["SameT4", "RedT4", "BlueT4", "YellowT4"],
                BookT3: ["SameT3", "RedT3", "BlueT3", "YellowT3"],
                BookT2: ["SameT2", "RedT2", "BlueT2", "YellowT2"],
                BookT1: ["SameT1", "RedT1", "BlueT1", "YellowT1"],
                Other: ["Major", "DailyChip"],
              }),
              option_command: ["first"],
              layout: "vert",
            },
          ),
          // An option repeated (RedT4), an entry outside the definition (Gone),
          // an undeclared command (reset) and long names; first is declared, so
          // it stays a legal entry next to them
          GroupEdge: arg(
            "FilterOrder",
            "GroupEdge",
            "filter-order-group",
            [
              "RedT4",
              "RedT4",
              "Gone",
              "Major",
              "first",
              "reset",
              "YellowT3",
              "OrdnanceTestingReportT3",
              "BlueT2",
              "BlueT2",
              "DevelopmentMaterialT3",
            ],
            {
              name: "filter-order-group (edge)",
              help: "RedT4 and BlueT2 repeat, Gone is not an option, reset is not a declared command, the last names are long",
              ...groups({
                BookT4: ["SameT4", "RedT4", "BlueT4"],
                BookT3: ["SameT3", "RedT3", "YellowT3"],
                BookT2: ["SameT2", "BlueT2"],
                BookT1: ["SameT1"],
                Other: ["Major", "DailyChip"],
              }),
              option_command: ["first"],
              layout: "vert",
            },
          ),
        },
      },
    ),
    // dt=filter-regex shows the pills of the decoded items and opens the single
    // column editor: every row is an inline level selector, the last row is the
    // always visible constructor (see FilterRegexDialog.svelte)
    FilterRegex: makeCard(
      info("FilterRegex", "Filter Regex", "dt=filter-regex · single column, inline level selects"),
      {
        FilterRegex: {
          // The levels of a research filter: the series, the family (a genre, a
          // rarity or a ship) and the detail (a duration or a project number).
          // The backend groups the tables by the levels they are keyed by and
          // orders them from the most specific to the fallback, the keys are the
          // level values joined by the separator
          Filter: arg("FilterRegex", "Filter", "filter-regex", ["S9-DR-0.5", "S9-E-315", "Q-1", "0.5", "reset"], {
            name: "filter-regex",
            help: "Research priority, three levels decoded by pattern; reset is a command",
            levels: [
              { name: "series", option: [{ match: [], option: { "": ["S8", "S9"] } }] },
              {
                name: "family",
                option: [
                  // "agir" is decoded by "pattern" but no table offers it: the
                  // edge card uses it to demo an item outside the level tables
                  { match: ["series"], option: { S9: ["B", "C", "D", "Q", "DR", "E"] } },
                  { match: [], option: { "": ["B", "C", "D", "Q", "DR"] } },
                ],
              },
              {
                name: "detail",
                option: [
                  { match: ["series", "family"], option: { "S9-E": ["2", "031", "315"] } },
                  { match: ["family"], option: { B: ["4"], Q: ["0.5", "1", "2", "4", "002", "010"] } },
                  { match: [], option: { "": ["0.5", "1", "2"] } },
                ],
              },
            ],
            pattern: "(?<series>S[1-9])?-?(?<family>DR|PRY|agir|[BCDEGHQT])?-?(?<detail>\\d{3}|\\d\\.\\d|\\d\\d?)?",
            // The commands wrap and stop at three lines: a dozen of them shows
            // the folding, reset is used by the value above
            option_command: [
              "reset",
              "shortest",
              "cheapest",
              "first",
              "rerun",
              "night",
              "event",
              "major",
              "daily",
              "weekly",
              "extra",
            ],
            option_i18n: { S9: "Series 9", DR: "DR ship", "0.5": "0.5 h", reset: "reset" },
            layout: "vert",
          }),
          // A repeated item, an item the pattern can not read (S9-X-1), an item
          // that decodes to a value outside the level tables (S8-agir-0.5: "agir"
          // is decoded by "pattern" but is not declared in "levels" at all), an
          // undeclared command (shortest) and names long enough to truncate
          FilterEdge: arg(
            "FilterRegex",
            "FilterEdge",
            "filter-regex",
            [
              "S9-DR-0.5",
              "S9-DR-0.5",
              "S9-X-1",
              "S8-agir-0.5",
              "S9-E-315",
              "reset",
              "shortest",
              "GearDesignPlanT3-OrdnanceTestingReportT3",
            ],
            {
              name: "filter-regex (edge)",
              help: "S9-DR-0.5 repeats, S9-X-1 is not decoded by pattern, S8-agir-0.5 names a family the level tables never offer, shortest is not a declared command",
              levels: [
                { name: "series", option: [{ match: [], option: { "": ["S8", "S9"] } }] },
                {
                  name: "family",
                  option: [
                    { match: ["series"], option: { S9: ["B", "C", "D", "Q", "DR", "E"] } },
                    { match: [], option: { "": ["B", "C", "D", "Q", "DR"] } },
                  ],
                },
                {
                  name: "detail",
                  option: [
                    { match: ["series", "family"], option: { "S9-E": ["2", "031", "315"] } },
                    { match: ["family"], option: { B: ["4"] } },
                    { match: [], option: { "": ["0.5", "1", "2"] } },
                  ],
                },
              ],
              pattern: "(?<series>S[1-9])?-?(?<family>DR|PRY|agir|[BCDEGHQT])?-?(?<detail>\\d{3}|\\d\\.\\d|\\d\\d?)?",
              option_command: ["reset"],
              layout: "vert",
            },
          ),
        },
      },
    ),
    // Enable is only displayed in the card badge, so both states are shown here
    EnableOn: schedulerCard("card-ArgInput-EnableOn", "Enable · On", "dt=enable · card badge, click to toggle", true),
    EnableOff: schedulerCard(
      "card-ArgInput-EnableOff",
      "Enable · Off",
      "dt=enable · card badge, click to toggle",
      false,
    ),
    // Advanced settings: an arg marked `advanced` stays hidden until the cog of
    // the card header is opened (see $lib/components/arg/ArgCard.svelte). The
    // cards below differ by their scheduler only, so the position of the cog in
    // both header shapes can be compared
    AdvancedScheduler: advancedCard(
      "card-ArgInput-AdvancedScheduler",
      "Advanced · With Scheduler",
      "cog in the card header · scheduler args can be advanced too",
      true,
    ),
    AdvancedPlain: advancedCard(
      "card-ArgInput-AdvancedPlain",
      "Advanced · No Scheduler",
      "cog in the card header · no Enable badge, the toggle stands alone",
      false,
    ),
  };

  // --- Reset support ---

  /**
   * Card groups as [groupName, args] pairs, the `_info` pseudo group excluded.
   * Object spread of an index-signature type does not propagate the index
   * signature, so the cast is needed to iterate the groups of a CardData.
   */
  function groupEntries(card: CardData): [string, Record<string, ArgData>][] {
    return Object.entries(card).filter(([groupName]) => groupName !== "_info") as [string, Record<string, ArgData>][];
  }

  function pathKey(cardName: string, groupName: string, argName: string) {
    return `${cardName}/${groupName}/${argName}`;
  }

  // This page has no backend, so reset restores the mock values. They are
  // captured here, before $state() makes the mock data reactive.
  const DEFAULTS = new Map<string, any>();
  for (const [cardName, card] of Object.entries(mockData)) {
    for (const [groupName, groupData] of groupEntries(card)) {
      for (const [argName, argData] of Object.entries(groupData)) {
        DEFAULTS.set(pathKey(cardName, groupName, argName), argData.value);
      }
    }
  }

  let data = $state(mockData);

  /**
   * Path of an arg inside the mock data, matched by object identity, so that
   * reset reads the default value of the very arg that was reset.
   */
  function locate(argData: ArgData): string | undefined {
    for (const [cardName, card] of Object.entries(data)) {
      for (const [groupName, groupData] of groupEntries(card)) {
        for (const [argName, value] of Object.entries(groupData)) {
          if (value === argData) return pathKey(cardName, groupName, argName);
        }
      }
    }
    return undefined;
  }

  // --- Handlers ---

  // There is no RPC on this page: an edit only updates the mock data, the
  // payload that would be sent to the backend is logged instead.
  function handleEdit(argData: ArgData) {
    console.log("edit", argData.task, argData.group, argData.arg, argData.value);
  }

  function handleReset(argData: ArgData) {
    const key = locate(argData);
    if (key === undefined) return;
    argData.value = DEFAULTS.get(key);
  }

  function handleCardReset(cardInfo: InfoData) {
    const cardName = Object.entries(data).find(([, card]) => card._info.card === cardInfo.card)?.[0];
    if (cardName === undefined) return;
    for (const [groupName, groupData] of groupEntries(data[cardName])) {
      for (const [argName, argData] of Object.entries(groupData)) {
        const value = DEFAULTS.get(pathKey(cardName, groupName, argName));
        if (value !== undefined) argData.value = value;
      }
    }
  }
</script>

<ScrollAreaOnBackground viewportClasses="container mx-auto flex flex-col gap-6 p-6 pb-20">
  <div class="space-y-2">
    <h1 class="text-3xl font-bold">Arg Input</h1>
    <p class="text-sm text-muted-foreground">
      One card per arginput component, rendered by
      <code class="rounded bg-muted px-1">ArgCardList</code>. The values are mock data: an edit only updates the page
      state (the payload is logged to console) and the reset button restores the initial values, no backend request is
      made.
    </p>
    <p class="text-sm text-muted-foreground">
      The last two cards demo the advanced settings: a row marked
      <code class="rounded bg-muted px-1">advanced: 1</code> stays out of the card until the cog of the card header is
      opened, and also comes on screen as soon as its value differs from the default (edit a row to see it, reset to put
      it back). <code class="rounded bg-muted px-1">advanced: 2</code> names a row that only the cog ever reveals, whatever
      its value is. A row revealed next to the plain ones carries a gray pill, and a card without an advanced arg has no cog
      at all. Opening the cog also expands every folded help, and the question mark of a row stays on screen either way.
    </p>
  </div>

  <ArgCardList class="w-full" bind:data {handleEdit} {handleReset} {handleCardReset} />
</ScrollAreaOnBackground>
