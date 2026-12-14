import type {FormEvent, MouseEvent, ReactNode} from 'react';

type Value = boolean | string | null;
type Form = (action: string, children: ReactNode, className?: string) => ReactNode;

// docs/editions.md 2c: the parts of an extension read their own fields of the controls data with their own type.
export type SecurityPreview = {token: string; name: string; version: number;
  changes: {key: string; label: string; before: Value; after: Value}[]};
export type ControlsData = {available: boolean; revision: number | null; values: Record<string, Value>;
  fields: {key: string; label: string; value: Value}[];
  runtime: {status: string; note: string; in_force: string}};
export type ReadOnlyConnector = {label: string; revision: number; attested: boolean};

export type SecurityData = Record<string, unknown>;

/* docs/editions.md: an extension adds sections, cards and overview lines through the Security slots. */
/** What a Security slot entry receives. `data` is the page snapshot; an entry reads its own fields of it. */
export type SecurityProps = {data: SecurityData; loading: boolean; csrf: string; form: Form;
  submit: (event: FormEvent<HTMLFormElement>, action: string) => void; status: (enabled: boolean) => ReactNode;
  /** The reply of the last `preview` action and the form that asked for it. */
  preview: {reply: Record<string, unknown>; body: FormData} | null; clearPreview: () => void;
  /** The review replies of the actions, by the reply field that an entry names in `reviews`. */
  reviews: Record<string, unknown>; clearReview: (field: string) => void;
  /** Whether the Model access section shows its cards. */
  models: boolean};
/** The data of a `security.section` entry: a section that an extension adds. The entry's order places it among the
 * open sections (OPEN_SECTIONS). */
export type SecuritySection = {key: string; title: string; cards: string[]; summary(data: SecurityData): string};
/** The data of a `security.card` entry: cards by card id (a card shows when its node is not empty), the places of its
 * cards, the anchors inside them, the reply fields that hold a review, and parts and texts of the open cards. */
export type SecurityCards = {cards?: (props: SecurityProps) => Record<string, ReactNode>;
  places?: Record<string, {section: string; before?: string}>; anchors?: Record<string, string>; reviews?: string[];
  policy?: (props: SecurityProps) => ReactNode;
  /** A part that takes the place of the authenticator choice of the Sign-in policy card, when it gives one. */
  authenticator?: (props: SecurityProps) => ReactNode;
  /** A part of the message of a value that shows once, between its kind and the value. */
  oneTime?: (value: Record<string, unknown>) => ReactNode;
  /** The actions whose form empties after it succeeds, and the actions that end the reply of `preview`. */
  resets?: string[]; ends?: string[];
  /** The actions whose success tells the Groups tab that the company policy changed. */
  policyChanges?: RegExp;
  controlsCard?: ControlsCard;
  operations?: {missing: string; ready: string; description: string}; controls?: ControlsParts;
  /** The head of the standalone page for a snapshot: a part in the place of the back link, and the eyebrow. */
  head?(data: SecurityData): {back: ReactNode; eyebrow: string} | null;
  /** The cards that a snapshot hides, as the server's `hidden_cards` does. */
  hides?(data: SecurityData): string[]};
/** The parts of the company controls that an extension gives. */
export type ControlsParts = {shown?: (key: string, values: Record<string, boolean | string | null>) => boolean;
  connectors?(data: SecurityData): ReadOnlyConnector[] | undefined; runtime?: (props: SecurityProps) => ReactNode;
  connectorAction?: (item: ReadOnlyConnector, props: SecurityProps) => ReactNode};
/** The head, the texts and the first part of the company controls card that an extension gives. While an entry gives
 * them, the controls start closed. */
export type ControlsCard = {title: string; intro: string; note: string; apply: (preview: SecurityPreview) => string;
  top: (props: ControlsPartProps) => ReactNode};
/** What the first part of the company controls card receives. */
export type ControlsPartProps = {data: ControlsData; loading: boolean; clearPreview: () => void;
  display: (value: boolean | string | null) => string; form: Form};
/** The data of a `security.overview` entry: the title and the overview line parts that an extension gives an open
 * section. An entry with `top` gives a part above the list of sections; `link` gives the address and the click handler
 * of a link to the card `anchor`. */
export type SecurityOverview = {section?: string; title?: string; summary?(data: SecurityData): string[];
  top?(props: {data: SecurityData; link: OverviewLink}): ReactNode;
  /** The name of the section in Go to, for an entry whose section the open page does not have. */
  goTo?: string};
export type OverviewLink = (anchor: string) => {href: string; onClick: (event: MouseEvent) => void};
