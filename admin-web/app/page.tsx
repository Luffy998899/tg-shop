"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import ResourceWorkspace from "./components/ResourceWorkspace";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

type Overview = {
  gross_sales_today: string;
  orders_today: number;
  pending_delivery: number;
  open_deposits: number;
  credited_deposits: number;
  customers: number;
  gross_sales_7d: string; gross_sales_month: string; gross_sales_total: string; orders_month: number;
  average_order_value: string; new_customers_today: number; low_stock_products: number; open_replacements: number;
  revenue_chart: { date: string; revenue: string }[]; orders_chart: { date: string; orders: number }[];
  deposits_chart: { date: string; deposits: number }[]; customers_chart: { date: string; customers: number }[];
  category_sales: { category: string; revenue: string }[]; product_sales: { product: string; quantity: number; revenue: string }[];
  delivery_split: { method: string; quantity: number }[]; payment_split: { asset: string; count: number }[]; tier_distribution: { tier: string; customers: number }[];
};

type Transaction = {
  hash: string;
  amount: string;
  confirmations: number;
  block_number: number;
  block_timestamp: string;
  receiver: string;
};

type Payment = {
  id: string;
  code: string;
  customer: { telegram_id: number; username: string | null; name: string };
  network: string;
  asset: string;
  expected_amount: string;
  credit_amount: string;
  receiver: string;
  status: string;
  expires_at: string;
  created_at: string;
  transactions: Transaction[];
  kind?: "invoice" | "deposit";
  deposit_address_id?: string | null;
  sweep?: { asset?: string; status: string; amount: string; transfer_tx_hash?: string | null; funding_tx_hash?: string | null; gas_return_tx_hash?: string | null; gas_returned_amount?: string; error?: string | null; force?: boolean } | null;
};
type PaymentDetail = Payment & { wallet_balance: string; timeline: { type: string; created_at: string; tx_hash?: string; confirmations?: number; balance_after?: string }[] };

type PaymentPage = { items: Payment[]; total: number; limit: number; offset: number };
type BnbRecoveryJob = { id: string; status: string; amount_bnb: string; address: string; source_tx_hash: string; transfer_tx_hash: string | null; error: string | null; created_at: string; customer: string };
type Category = { id: string; name: string; emoji: string; is_active?: boolean };
type Product = { id: string; category_id: string | null; name: string; emoji: string; emoji_id: string; restock_emoji: string; restock_emoji_id: string; description: string; announcement_message: string; restock_message: string; delivery_instructions: string; price: string; currency: string; delivery_mode: string; warranty_days: number; is_active: boolean; inventory_count: number; bulk_prices?: { min_quantity: number; unit_price: string }[] };
type ProductDraft = { category_id: string; name: string; emoji: string; emoji_id: string; restock_emoji: string; restock_emoji_id: string; description: string; announcement_message: string; restock_message: string; delivery_instructions: string; price: string; delivery_mode: string; warranty_value: string; warranty_unit: "days" | "months" | "years"; warranty_original_days: number | null };
type StockEntry = { id: string; value: string; created_at: string };
type BotButton = { id: string; label: string; quick_label: string; action: string; emoji: string; emoji_id: string; style: string; enabled: boolean; url?: string | null };
type BotUI = { brand_name: string; welcome_title: string; greeting: string; intro: string; feature_lines: string[]; prompt: string; text_order: string[]; text_style: string; buttons_per_row: number; buttons: BotButton[]; quick_menu_enabled: boolean };
type EmojiSticker = { id: string; emoji: string; animated: boolean; video: boolean };
type View = "Overview" | "Deposits" | "Products" | "Bot Studio" | "Orders" | "Pending Delivery" | "Customers" | "Wallet Transactions" | "Categories" | "Inventory" | "Replacements" | "Customer Tiers" | "Coupons" | "Broadcasts" | "Reports" | "Admins & Roles" | "Audit Logs" | "Settings" | "Health";
const viewRoutes: Record<View, string> = { Overview: "/overview", Orders: "/orders", "Pending Delivery": "/pending-delivery", Products: "/products", Categories: "/categories", Inventory: "/inventory", Customers: "/customers", Replacements: "/replacements", "Customer Tiers": "/customer-tiers", Deposits: "/deposits", "Wallet Transactions": "/wallet-transactions", Coupons: "/coupons", Broadcasts: "/broadcasts", Reports: "/reports", "Bot Studio": "/bot-studio", "Admins & Roles": "/admins", "Audit Logs": "/audit-logs", Settings: "/settings", Health: "/health" };
type AdminOrder = { id: string; code: string; status: string; total: string; created_at: string; customer: { telegram_id: number; username: string | null; name: string }; items: { name: string; quantity: number; unit_price: string }[] };
type CustomerRecord = { id: string; telegram_id: number; username: string | null; name: string; balance: string; lifetime_spend: string; tier: string; created_at: string };
type WalletRecord = { id: string; kind: string; amount: string; balance_after: string; reference: string; customer: string; telegram_id: number; created_at: string };
type OrderDetail = AdminOrder & { subtotal: string; discount: string; delivery_content: string | null; events: { type: string; actor: string; details: Record<string, unknown>; created_at: string }[] };
type SearchRow = { id: string; label: string; status?: string; telegram_id?: number; price?: string };
type CustomerDetail = CustomerRecord & { orders: { id: string; code: string; status: string; total: string; created_at: string }[]; deposits: { id: string; code: string; status: string; amount: string; created_at: string }[]; wallet_transactions: { id: string; kind: string; amount: string; reference: string; created_at: string }[] };
// Telegram custom emoji IDs are references, not browser-renderable emoji.
const categoryIconPreview = (value: string) => {
  const icon = value.trim();
  return /^:?[0-9]{1,32}:?$/.test(icon) ? "🛍" : icon || "🛍";
};
const emptyProductDraft = (): ProductDraft => ({ category_id: "", name: "", emoji: "✨", emoji_id: "", restock_emoji: "✅", restock_emoji_id: "", description: "", announcement_message: "", restock_message: "", delivery_instructions: "", price: "", delivery_mode: "MANUAL_ADMIN", warranty_value: "7", warranty_unit: "days", warranty_original_days: null });
const warrantyLabel = (days: number) => days <= 0 ? "No warranty" : Math.abs(days - Math.round(days / 365) * 365) <= 15 ? `${Math.round(days / 365)} ${Math.round(days / 365) === 1 ? "year" : "years"}` : days % 30 === 0 ? `${days / 30} ${days / 30 === 1 ? "month" : "months"}` : `${days} ${days === 1 ? "day" : "days"}`;
const warrantyDraft = (days: number): Pick<ProductDraft, "warranty_value" | "warranty_unit"> => {
  const years = Math.round(days / 365);
  if (years > 0 && Math.abs(days - years * 365) <= 15) return { warranty_value: String(years), warranty_unit: "years" };
  if (days > 0 && days % 30 === 0) return { warranty_value: String(days / 30), warranty_unit: "months" };
  return { warranty_value: String(days), warranty_unit: "days" };
};
const warrantyDisplay = (days: number) => days <= 0 ? "No warranty" : `${warrantyLabel(days)} warranty`;
const textBlockNames: Record<string, string> = { title: "Welcome title", greeting: "Greeting", intro: "Intro text", features: "Feature list", prompt: "Prompt" };
const botActionNames: Record<string, string> = { "shop:home": "Open shop", "wallet:funds": "Deposit funds", "wallet:home": "Open wallet", "profile:home": "Open profile", "orders:list": "Purchase history", "referrals:home": "Refer & Earn", "menu:support": "Contact support", "menu:warranty": "Warranty details", "menu:api": "API information", home: "Home screen", url: "Open a link" };

const money = (value: string | number) => new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", maximumFractionDigits: 6,
}).format(Number(value));

const date = (value: string) => new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium", timeStyle: "short",
}).format(new Date(value));

function Status({ value }: { value: string }) {
  return <span className={`status status-${value.toLowerCase()}`}><i />{value.replaceAll("_", " ")}</span>;
}

function OverviewChart({ title, data, categoryKey, valueKey, series = false }: { title: string; data: Record<string, string | number>[]; categoryKey: string; valueKey: string; series?: boolean }) {
  const dateTick = (value: string) => new Date(`${value}T00:00:00`).toLocaleDateString(undefined, { weekday: "short" });
  const valueTick = (value: number) => valueKey === "revenue" ? money(value) : String(Math.round(value));
  const tooltipValue = (value: number) => valueKey === "revenue" ? money(value) : new Intl.NumberFormat().format(value);
  return <article className="panel overview-chart"><div className="panel-heading"><div><p className="eyebrow">LIVE DATABASE DATA</p><h3>{title}</h3></div></div>{data.length ? <div style={{ width: "100%", height: 230 }}><ResponsiveContainer>{series ? <LineChart data={data} margin={{ top: 10, right: 12, left: 2, bottom: 0 }}><CartesianGrid stroke="#282d2a" vertical={false} /><XAxis dataKey={categoryKey} tickFormatter={dateTick} tick={{ fill: "#8c9691", fontSize: 10 }} axisLine={false} tickLine={false} /><YAxis allowDecimals={valueKey === "revenue"} tickFormatter={valueTick} tick={{ fill: "#8c9691", fontSize: 10 }} axisLine={false} tickLine={false} width={58} /><Tooltip labelFormatter={dateTick} formatter={tooltipValue} contentStyle={{ background: "#171b19", border: "1px solid #343a36", borderRadius: 8 }} /><Line type="monotone" dataKey={valueKey} stroke="#9295ff" strokeWidth={3} dot={{ r: 3, fill: "#c4c5ff", strokeWidth: 0 }} activeDot={{ r: 5 }} /></LineChart> : <BarChart data={data} margin={{ top: 10, right: 12, left: 2, bottom: 0 }}><CartesianGrid stroke="#282d2a" vertical={false} /><XAxis dataKey={categoryKey} tick={{ fill: "#8c9691", fontSize: 10 }} axisLine={false} tickLine={false} /><YAxis allowDecimals={false} tickFormatter={valueTick} tick={{ fill: "#8c9691", fontSize: 10 }} axisLine={false} tickLine={false} width={58} /><Tooltip formatter={tooltipValue} contentStyle={{ background: "#171b19", border: "1px solid #343a36", borderRadius: 8 }} /><Bar dataKey={valueKey} fill="#9295ff" radius={[4, 4, 0, 0]} /></BarChart>}</ResponsiveContainer></div> : <div className="empty-state">No records in this period.</div>}</article>;
}

export default function Home() {
  const pathname = usePathname();
  const [authenticated, setAuthenticated] = useState(false);
  const [checkingSession, setCheckingSession] = useState(true);
  const [token, setToken] = useState("");
  const [loginError, setLoginError] = useState("");
  const [view, setView] = useState<View>("Overview");

  function navigate(next: View) {
    setView(next);
    const target = viewRoutes[next];
    if (target && window.location.pathname !== target) window.history.pushState(null, "", target);
  }
  const [overview, setOverview] = useState<Overview | null>(null);
  const [payments, setPayments] = useState<Payment[]>([]);
  const [paymentsTotal, setPaymentsTotal] = useState(0);
  const [sweepingAllDeposits, setSweepingAllDeposits] = useState(false);
  const [sweepBatchNotice, setSweepBatchNotice] = useState("");
  const [bnbRecoveryHash, setBnbRecoveryHash] = useState("");
  const [savingBnbRecovery, setSavingBnbRecovery] = useState(false);
  const [bnbRecoveryNotice, setBnbRecoveryNotice] = useState("");
  const [bnbRecoveryJobs, setBnbRecoveryJobs] = useState<BnbRecoveryJob[]>([]);
  const [paymentQuery, setPaymentQuery] = useState("");
  const [paymentSearch, setPaymentSearch] = useState("");
  const [paymentPage, setPaymentPage] = useState(0);
  const [products, setProducts] = useState<Product[]>([]);
  const [categories, setCategories] = useState<Category[]>([]);
  const [productDraft, setProductDraft] = useState<ProductDraft>(emptyProductDraft);
  const [productBulkPrices, setProductBulkPrices] = useState<{ min_quantity: string; unit_price: string }[]>([]);
  const [editingProductId, setEditingProductId] = useState<string | null>(null);
  const [productFormOpen, setProductFormOpen] = useState(false);
  const [savingProduct, setSavingProduct] = useState(false);
  const [productToDelete, setProductToDelete] = useState<Product | null>(null);
  const [deletingProduct, setDeletingProduct] = useState(false);
  const [productDeleteError, setProductDeleteError] = useState("");
  const [categoryFormOpen, setCategoryFormOpen] = useState(false);
  const [editingCategoryId, setEditingCategoryId] = useState<string | null>(null);
  const [categoryToDelete, setCategoryToDelete] = useState<Category | null>(null);
  const [deletingCategory, setDeletingCategory] = useState(false);
  const [categoryDeleteError, setCategoryDeleteError] = useState("");
  const [categoryName, setCategoryName] = useState("");
  const [categoryEmoji, setCategoryEmoji] = useState("🛍");
  const [savingCategory, setSavingCategory] = useState(false);
  const [stockProduct, setStockProduct] = useState<Product | null>(null);
  const [stockDraft, setStockDraft] = useState("");
  const [savingStock, setSavingStock] = useState(false);
  const [stockResult, setStockResult] = useState("");
  const [stockEntries, setStockEntries] = useState<StockEntry[]>([]);
  const [stockLoading, setStockLoading] = useState(false);
  const [stockEditId, setStockEditId] = useState<string | null>(null);
  const [stockEditValue, setStockEditValue] = useState("");
  const [stockDeleteId, setStockDeleteId] = useState<string | null>(null);
  const [stockItemError, setStockItemError] = useState("");
  const [stockItemBusy, setStockItemBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState("");
  const [botUi, setBotUi] = useState<BotUI | null>(null);
  const [botUiDraft, setBotUiDraft] = useState<BotUI | null>(null);
  const [savingBotUi, setSavingBotUi] = useState(false);
  const [botUiNotice, setBotUiNotice] = useState("");
  const [activeEmojiButton, setActiveEmojiButton] = useState<number | null>(null);
  const [activeProductEmojiPicker, setActiveProductEmojiPicker] = useState<"product" | "restock" | null>(null);
  const [emojiPack, setEmojiPack] = useState("FinanceEmoji");
  const [emojiChoices, setEmojiChoices] = useState<EmojiSticker[]>([]);
  const [emojiQuery, setEmojiQuery] = useState("");
  const [loadingEmoji, setLoadingEmoji] = useState(false);
  const [orders, setOrders] = useState<AdminOrder[]>([]);
  const [ordersTotal, setOrdersTotal] = useState(0);
  const [orderPage, setOrderPage] = useState(0);
  const [orderSearch, setOrderSearch] = useState("");
  const [orderStatus, setOrderStatus] = useState("");
  const [deliveryOrder, setDeliveryOrder] = useState<AdminOrder | null>(null);
  const [deliveryContent, setDeliveryContent] = useState("");
  const [savingDelivery, setSavingDelivery] = useState(false);
  const [customers, setCustomers] = useState<CustomerRecord[]>([]);
  const [walletTransactions, setWalletTransactions] = useState<WalletRecord[]>([]);
  const [adjustCustomer, setAdjustCustomer] = useState<CustomerRecord | null>(null);
  const [adjustmentAmount, setAdjustmentAmount] = useState("");
  const [adjustmentReason, setAdjustmentReason] = useState("");
  const [creditUsername, setCreditUsername] = useState("");
  const [creditAmount, setCreditAmount] = useState("");
  const [creditReason, setCreditReason] = useState("Admin wallet credit");
  const [walletCreditNotice, setWalletCreditNotice] = useState("");
  const [globalSearch, setGlobalSearch] = useState("");
  const [searchResults, setSearchResults] = useState<{ orders: SearchRow[]; customers: SearchRow[]; products: SearchRow[] } | null>(null);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [readAlerts, setReadAlerts] = useState<Record<string, number>>({});
  const [profileOpen, setProfileOpen] = useState(false);
  const [selectedOrder, setSelectedOrder] = useState<OrderDetail | null>(null);
  const [selectedPayment, setSelectedPayment] = useState<PaymentDetail | null>(null);
  const [selectedCustomer, setSelectedCustomer] = useState<CustomerDetail | null>(null);

  async function openFinancePage(page: "Customers" | "Wallet Transactions") {
    navigate(page);
    setLoading(true); setError("");
    try {
      const resource = page === "Customers" ? "customers" : "wallet-transactions";
      const response = await fetch(`/api/admin?resource=${resource}&limit=100`, { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? `Could not load ${page.toLowerCase()}.`);
      if (page === "Customers") setCustomers(data.items); else setWalletTransactions(data.items);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not load records."); }
    finally { setLoading(false); }
  }

  async function adjustWallet(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!adjustCustomer) return;
    setLoading(true); setError("");
    try {
      const response = await fetch(`/api/admin?resource=customers&id=${adjustCustomer.id}`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ amount: Number(adjustmentAmount), reason: adjustmentReason }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not adjust wallet.");
      setAdjustCustomer(null); setAdjustmentAmount(""); setAdjustmentReason("");
      await openFinancePage("Customers");
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not adjust wallet."); }
    finally { setLoading(false); }
  }

  async function grantWalletByUsername(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoading(true); setError(""); setWalletCreditNotice("");
    try {
      const response = await fetch("/api/admin?resource=wallet-credit", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: creditUsername, amount: Number(creditAmount), reason: creditReason }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not credit wallet.");
      setCreditUsername(""); setCreditAmount(""); setCreditReason("Admin wallet credit");
      await openFinancePage("Customers");
      setWalletCreditNotice(`Credited ${money(data.amount)} to @${data.customer}. New balance: ${money(data.balance_after)}.`);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not credit wallet."); }
    finally { setLoading(false); }
  }

  async function openOrders(pending: boolean, search = orderSearch, status = orderStatus, page = 0) {
    const nextView = pending ? "Pending Delivery" : "Orders";
    navigate(nextView);
    setOrderPage(page);
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({ resource: "orders", limit: "25", offset: String(page * 25) });
      if (pending) params.set("pending", "true");
      if (search.trim()) params.set("search", search.trim());
      if (!pending && status) params.set("status", status);
      const response = await fetch(`/api/admin?${params.toString()}`, { cache: "no-store" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not load orders.");
      setOrders(result.items);
      setOrdersTotal(result.total);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not load orders.");
    } finally { setLoading(false); }
  }

  async function openOrderDetail(order: AdminOrder) {
    setError("");
    try {
      const response = await fetch(`/api/admin?resource=orders&id=${order.id}`, { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not load the order details.");
      setSelectedOrder(data);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not load the order details."); }
  }

  async function openPaymentDetail(payment: Payment) {
    setError("");
    try {
      const response = await fetch(`/api/admin?resource=payments&id=${payment.id}`, { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not load the deposit details.");
      setSelectedPayment(data);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not load the deposit details."); }
  }

  async function requestAllDepositSweeps() {
    if (!window.confirm("Queue a manual sweep for every verified customer deposit wallet with funds eligible to sweep? This bypasses the $10 threshold. Wallets with unconfirmed deposits will be skipped for now. Each source wallet needs its own BNB gas transaction.")) return;
    setError("");
    setSweepBatchNotice("");
    setSweepingAllDeposits(true);
    try {
      const response = await fetch("/api/admin?resource=deposit-sweep-all", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not queue the deposit sweeps.");
      const summary = [`Queued ${data.queued} wallet${data.queued === 1 ? "" : "s"}`];
      if (data.already_active) summary.push(`${data.already_active} already in progress`);
      if (data.awaiting_credit) summary.push(`${data.awaiting_credit} waiting for payment confirmation`);
      if (data.already_swept) summary.push(`${data.already_swept} already swept`);
      setSweepBatchNotice(summary.join(" · "));
      const refreshed = await fetch(`/api/admin?resource=payments&limit=20&offset=${paymentPage * 20}&search=${encodeURIComponent(paymentSearch)}`, { cache: "no-store" });
      if (refreshed.ok) { const page: PaymentPage = await refreshed.json(); setPayments(page.items); setPaymentsTotal(page.total); }
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not queue the deposit sweeps."); }
    finally { setSweepingAllDeposits(false); }
  }

  async function refreshBnbRecoveries() {
    const response = await fetch("/api/admin?resource=deposit-bnb-recoveries", { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not load BNB recovery sweeps.");
    setBnbRecoveryJobs(data.items);
  }

  async function requestBnbRecovery(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const txHash = bnbRecoveryHash.trim();
    if (!/^0x[a-fA-F0-9]{64}$/.test(txHash)) { setError("Enter a valid BNB Smart Chain transaction hash."); return; }
    if (!window.confirm("Queue recovery of this confirmed native BNB payment? The worker will send the available BNB from its registered customer deposit address to the configured treasury wallet, minus network fees. This on-chain transfer cannot be undone.")) return;
    setError(""); setBnbRecoveryNotice(""); setSavingBnbRecovery(true);
    try {
      const response = await fetch("/api/admin?resource=deposit-bnb-recoveries", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ tx_hash: txHash }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not queue the BNB recovery.");
      setBnbRecoveryHash("");
      setBnbRecoveryNotice(data.already_queued ? `This transfer already has a recovery job (${data.status}).` : `Recovery queued for ${data.receiver}. The payment was ${data.detected_amount_bnb} BNB.`);
      await refreshBnbRecoveries();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not queue the BNB recovery."); }
    finally { setSavingBnbRecovery(false); }
  }

  async function openCustomerDetail(customer: CustomerRecord) {
    try {
      const response = await fetch(`/api/admin?resource=customers&id=${customer.id}`, { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not load customer details.");
      setSelectedCustomer(data);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not load customer details."); }
  }

  async function deliverOrder(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!deliveryOrder) return;
    setSavingDelivery(true);
    setError("");
    try {
      const response = await fetch(`/api/admin?resource=orders&id=${deliveryOrder.id}&action=deliver`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content: deliveryContent }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not deliver this order.");
      setDeliveryOrder(null); setDeliveryContent("");
      await openOrders(true);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not deliver this order."); }
    finally { setSavingDelivery(false); }
  }

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [overviewResponse, paymentsResponse, productsResponse, categoryResponse] = await Promise.all([
        fetch("/api/admin?resource=overview", { cache: "no-store" }),
        fetch(`/api/admin?resource=payments&limit=20&offset=${paymentPage * 20}&search=${encodeURIComponent(paymentSearch)}`, { cache: "no-store" }),
        fetch("/api/admin?resource=catalog", { cache: "no-store" }),
        fetch("/api/admin?resource=categories", { cache: "no-store" }),
      ]);
      if ([overviewResponse, paymentsResponse, productsResponse, categoryResponse].some((response) => response.status === 401)) {
        setAuthenticated(false);
        throw new Error("Your admin session expired. Sign in again.");
      }
      const failedRequest = [
        { label: "Overview", response: overviewResponse },
        { label: "Payments", response: paymentsResponse },
        { label: "Products", response: productsResponse },
        { label: "Categories", response: categoryResponse },
      ].find(({ response }) => !response.ok);
      if (failedRequest) {
        const { label, response } = failedRequest;
        const data = await response.json().catch(() => null);
        const detail = typeof data?.detail === "string" ? data.detail
          : typeof data?.error === "string" ? data.error : "The API request failed.";
        throw new Error(`${label} could not load (HTTP ${response.status}): ${detail}`);
      }
      setOverview(await overviewResponse.json());
      const paymentPageData: PaymentPage = await paymentsResponse.json();
      setPayments(paymentPageData.items);
      setPaymentsTotal(paymentPageData.total);
      setProducts(await productsResponse.json());
      setCategories(await categoryResponse.json());
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not load dashboard data.");
    } finally {
      setLoading(false);
    }
  }, [paymentPage, paymentSearch]);

  async function openBotStudio() {
    navigate("Bot Studio");
    setError("");
    try {
      const response = await fetch("/api/admin?resource=bot-ui", { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not load bot appearance settings.");
      setBotUi(data);
      setBotUiDraft(data);
      setBotUiNotice("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not load bot appearance settings.");
    }
  }

  async function saveBotStudio(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!botUiDraft) return;
    setSavingBotUi(true);
    setError("");
    setBotUiNotice("");
    try {
      const response = await fetch("/api/admin?resource=bot-ui", {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(botUiDraft),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not save bot appearance settings.");
      setBotUi(data);
      setBotUiDraft(data);
      setBotUiNotice("Saved. The bot will use these changes on its next menu interaction.");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not save bot appearance settings.");
    } finally {
      setSavingBotUi(false);
    }
  }

  async function loadEmojiPack(pack: string, buttonIndex: number) {
    setEmojiPack(pack);
    setActiveEmojiButton(buttonIndex);
    setLoadingEmoji(true);
    setError("");
    try {
      const response = await fetch(`/api/admin?resource=bot-ui-emojis&pack=${encodeURIComponent(pack)}`, { cache: "no-store" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not load the emoji pack.");
      setEmojiChoices(result.stickers);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not load the emoji pack.");
      setEmojiChoices([]);
    } finally {
      setLoadingEmoji(false);
    }
  }

  async function loadProductEmojiPack(pack: string, target: "product" | "restock") {
    setEmojiPack(pack);
    setActiveProductEmojiPicker(target);
    setLoadingEmoji(true);
    setError("");
    try {
      const response = await fetch(`/api/admin?resource=bot-ui-emojis&pack=${encodeURIComponent(pack)}`, { cache: "no-store" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not load the emoji pack.");
      setEmojiChoices(result.stickers);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not load the emoji pack.");
      setEmojiChoices([]);
    } finally {
      setLoadingEmoji(false);
    }
  }

  function updateBotUI(patch: Partial<BotUI>) {
    setBotUiDraft((current) => current ? { ...current, ...patch } : current);
  }

  function updateBotButton(index: number, patch: Partial<BotButton>) {
    setBotUiDraft((current) => current ? {
      ...current, buttons: current.buttons.map((button, buttonIndex) => buttonIndex === index ? { ...button, ...patch } : button),
    } : current);
  }

  function moveBotButton(index: number, direction: -1 | 1) {
    setBotUiDraft((current) => {
      if (!current) return current;
      const next = [...current.buttons];
      const target = index + direction;
      if (target < 0 || target >= next.length) return current;
      [next[index], next[target]] = [next[target], next[index]];
      return { ...current, buttons: next };
    });
  }

  function moveTextBlock(index: number, direction: -1 | 1) {
    setBotUiDraft((current) => {
      if (!current) return current;
      const next = [...current.text_order];
      const target = index + direction;
      if (target < 0 || target >= next.length) return current;
      [next[index], next[target]] = [next[target], next[index]];
      return { ...current, text_order: next };
    });
  }

  function addBotButton() {
    if (!botUiDraft) return;
    const fallbackCustomEmoji = botUiDraft.buttons.find((button) => button.emoji_id)?.emoji_id ?? "";
    setBotUiDraft({ ...botUiDraft, buttons: [...botUiDraft.buttons, {
      id: crypto.randomUUID(), label: "New button", quick_label: "Menu", action: "shop:home", emoji: "🛍", emoji_id: fallbackCustomEmoji,
      style: "primary", enabled: true,
    }] });
  }

  function removeBotButton(index: number) {
    if (!botUiDraft) return;
    updateBotUI({ buttons: botUiDraft.buttons.filter((_, buttonIndex) => index !== buttonIndex) });
  }

  useEffect(() => {
    try {
      const stored = window.localStorage.getItem("nova-admin-read-alerts");
      if (stored) setReadAlerts(JSON.parse(stored) as Record<string, number>);
    } catch { setReadAlerts({}); }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => setPaymentSearch(paymentQuery.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [paymentQuery]);

  useEffect(() => {
    const query = globalSearch.trim();
    if (query.length < 2) { setSearchResults(null); return; }
    const timer = window.setTimeout(() => {
      fetch(`/api/admin?resource=search&q=${encodeURIComponent(query)}`, { cache: "no-store" })
        .then(async (response) => { const data = await response.json(); if (!response.ok) throw new Error("Search unavailable"); setSearchResults(data); })
        .catch(() => setSearchResults(null));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [globalSearch]);

  useEffect(() => {
    fetch("/api/session", { cache: "no-store" })
      .then((response) => response.json())
      .then((body) => {
        if (body.authenticated) {
          setAuthenticated(true);
          void loadDashboard();
        }
      })
      .catch(() => setLoginError("Could not check the admin session."))
      .finally(() => setCheckingSession(false));
  }, [loadDashboard]);

  // URL changes intentionally drive route loading; adding the view handlers here would rerun on each render.
  /* eslint-disable react-hooks/exhaustive-deps */
  useEffect(() => {
    const exactView = Object.entries(viewRoutes).find(([, route]) => route === pathname)?.[0];
    const root = `/${pathname.split("/")[1]}`;
    const pathView = (exactView ?? Object.entries(viewRoutes).find(([, route]) => route === root)?.[0] ?? "Overview") as View;
    if (pathView === "Orders" && pathname !== viewRoutes.Orders) {
      const orderId = pathname.split("/")[2];
      if (orderId) { setView("Orders"); void openOrderDetail({ id: orderId } as AdminOrder); return; }
    }
    if (pathView === "Customers" && pathname !== viewRoutes.Customers) {
      const customerId = pathname.split("/")[2];
      if (customerId) {
        void fetch(`/api/admin?resource=customers&id=${customerId}`, { cache: "no-store" }).then((response) => response.json()).then((data) => setSelectedCustomer(data)).catch(() => setError("Could not load customer details."));
      }
    }
    if (pathView === "Deposits" && pathname !== viewRoutes.Deposits) {
      const paymentId = pathname.split("/")[2];
      if (paymentId) void fetch(`/api/admin?resource=payments&id=${paymentId}`, { cache: "no-store" }).then((response) => response.json()).then((data) => setSelectedPayment(data)).catch(() => setError("Could not load deposit details."));
    }
    if (pathView === "Products" && pathname !== viewRoutes.Products) {
      const productId = pathname.split("/")[2];
      if (productId) void fetch("/api/admin?resource=catalog", { cache: "no-store" }).then((response) => response.json()).then((records: Product[]) => {
        const product = records.find((record) => record.id === productId);
        if (product) openEditProduct(product); else setError("Product not found.");
      }).catch(() => setError("Could not load product details."));
    }
    setView(pathView);
    if (pathView === "Orders") void openOrders(false);
    else if (pathView === "Pending Delivery") void openOrders(true);
    else if (pathView === "Deposits") void refreshBnbRecoveries().catch((caught) => setError(caught instanceof Error ? caught.message : "Could not load BNB recovery sweeps."));
    else if (pathView === "Customers" || pathView === "Wallet Transactions") void openFinancePage(pathView);
    else if (pathView === "Bot Studio") void openBotStudio();
  }, [pathname]);
  /* eslint-enable react-hooks/exhaustive-deps */

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoginError("");
    const response = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    const body = await response.json();
    if (!response.ok) {
      setLoginError(body.error ?? "Sign in failed.");
      return;
    }
    setToken("");
    setAuthenticated(true);
    await loadDashboard();
  }

  async function signOut() {
    await fetch("/api/session", { method: "DELETE" });
    setAuthenticated(false);
    setOverview(null);
    setPayments([]);
  }

  async function copy(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(label);
      window.setTimeout(() => setCopied(""), 1400);
    } catch {
      setError("Clipboard access is unavailable in this browser.");
    }
  }

  function openNewProduct() {
    setEditingProductId(null);
    setProductDraft(emptyProductDraft());
    setProductBulkPrices([]);
    setProductFormOpen(true);
  }

  function openEditProduct(product: Product) {
    setEditingProductId(product.id);
    setProductDraft({ category_id: product.category_id ?? "", name: product.name, emoji: product.emoji || "✨", emoji_id: product.emoji_id || "", restock_emoji: product.restock_emoji || "✅", restock_emoji_id: product.restock_emoji_id || "", description: product.description, announcement_message: product.announcement_message ?? "", restock_message: product.restock_message ?? "", delivery_instructions: product.delivery_instructions ?? "",
      price: product.price, delivery_mode: product.delivery_mode, ...warrantyDraft(product.warranty_days), warranty_original_days: product.warranty_days });
    setProductBulkPrices((product.bulk_prices ?? []).map((tier) => ({ min_quantity: String(tier.min_quantity), unit_price: tier.unit_price })));
    setProductFormOpen(true);
  }

  async function saveProduct(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSavingProduct(true);
    setError("");
    try {
      const response = await fetch(editingProductId ? `/api/admin?resource=catalog&id=${editingProductId}` : "/api/admin?resource=catalog", {
        method: editingProductId ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...productDraft, category_id: productDraft.category_id || null, price: Number(productDraft.price), warranty_days: productDraft.warranty_original_days ?? Number(productDraft.warranty_value) * (productDraft.warranty_unit === "years" ? 365 : productDraft.warranty_unit === "months" ? 30 : 1), bulk_prices: productBulkPrices.filter((tier) => tier.min_quantity && tier.unit_price).map((tier) => ({ min_quantity: Number(tier.min_quantity), unit_price: Number(tier.unit_price) })) }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not save product.");
      await loadDashboard();
      setProductFormOpen(false);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not save product.");
    } finally {
      setSavingProduct(false);
    }
  }

  async function toggleProduct(product: Product) {
    const confirmed = window.confirm(`${product.is_active ? "Disable" : "Enable"} ${product.name}?`);
    if (!confirmed) return;
    try {
      const response = await fetch(`/api/admin?resource=catalog&id=${product.id}&action=status`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ is_active: !product.is_active }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not update product status.");
      await loadDashboard();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not update product status."); }
  }

  async function deleteProduct() {
    if (!productToDelete) return;
    setDeletingProduct(true);
    setProductDeleteError("");
    try {
      const response = await fetch(`/api/admin?resource=catalog&id=${productToDelete.id}`, { method: "DELETE" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not delete product.");
      setProductToDelete(null);
      await loadDashboard();
    } catch (caught) {
      setProductDeleteError(caught instanceof Error ? caught.message : "Could not delete product.");
    } finally {
      setDeletingProduct(false);
    }
  }

  async function loadStock(productId: string, append = false) {
    setStockLoading(true);
    setStockItemError("");
    try {
      const offset = append ? stockEntries.length : 0;
      const response = await fetch(`/api/admin?resource=stock&id=${productId}&limit=100&offset=${offset}`);
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not load stock items.");
      setStockEntries((current) => append ? [...current, ...result.items] : result.items);
    } catch (caught) {
      setStockItemError(caught instanceof Error ? caught.message : "Could not load stock items.");
    } finally {
      setStockLoading(false);
    }
  }

  function openStock(product: Product) {
    setStockProduct(product);
    setStockDraft("");
    setStockResult("");
    setStockEntries([]);
    setStockEditId(null);
    setStockDeleteId(null);
    void loadStock(product.id);
  }

  async function updateStockItem(item: StockEntry) {
    if (!stockProduct) return;
    setStockItemBusy(true);
    setStockItemError("");
    try {
      const response = await fetch(`/api/admin?resource=stock&id=${stockProduct.id}&item_id=${item.id}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ value: stockEditValue }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not update stock item.");
      setStockEditId(null);
      await loadStock(stockProduct.id);
    } catch (caught) {
      setStockItemError(caught instanceof Error ? caught.message : "Could not update stock item.");
    } finally {
      setStockItemBusy(false);
    }
  }

  async function deleteStockItem() {
    if (!stockProduct || !stockDeleteId) return;
    setStockItemBusy(true);
    setStockItemError("");
    try {
      const response = await fetch(`/api/admin?resource=stock&id=${stockProduct.id}&item_id=${stockDeleteId}`, { method: "DELETE" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not delete stock item.");
      setStockDeleteId(null);
      setStockProduct((current) => current ? { ...current, inventory_count: result.available_stock } : current);
      await loadStock(stockProduct.id);
      await loadDashboard();
    } catch (caught) {
      setStockItemError(caught instanceof Error ? caught.message : "Could not delete stock item.");
    } finally {
      setStockItemBusy(false);
    }
  }

  async function saveStock(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!stockProduct) return;
    const items = stockDraft.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
    if (!items.length) { setError("Enter one stock item per line."); return; }
    setSavingStock(true);
    setError("");
    try {
      const response = await fetch(`/api/admin?resource=stock&id=${stockProduct.id}`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ items }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not add stock.");
      setStockResult(`${result.added} added · ${result.skipped_duplicates} duplicates skipped · ${result.available_stock} available`);
      setStockProduct((current) => current ? { ...current, inventory_count: result.available_stock } : current);
      setStockDraft("");
      await loadStock(stockProduct.id);
      await loadDashboard();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not add stock.");
    } finally {
      setSavingStock(false);
    }
  }

  async function saveCategory(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSavingCategory(true);
    setError("");
    try {
      const response = await fetch(editingCategoryId ? `/api/admin?resource=categories&id=${editingCategoryId}` : "/api/admin?resource=categories", {
        method: editingCategoryId ? "PATCH" : "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: categoryName, emoji: categoryEmoji }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? result.error ?? "Could not create category.");
      setCategoryFormOpen(false);
      setEditingCategoryId(null);
      setCategoryName("");
      await loadDashboard();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not create category.");
    } finally {
      setSavingCategory(false);
    }
  }

  async function setCategoryActive(category: Category) {
    try {
      const response = await fetch(`/api/admin?resource=categories&id=${category.id}&action=status`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ is_active: category.is_active === false }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not update category.");
      await loadDashboard();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not update category."); }
  }

  async function deleteCategory() {
    if (!categoryToDelete) return;
    setDeletingCategory(true);
    setCategoryDeleteError("");
    try {
      const response = await fetch(`/api/admin?resource=categories&id=${categoryToDelete.id}`, { method: "DELETE" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not delete category.");
      setCategoryToDelete(null);
      await loadDashboard();
    } catch (caught) {
      setCategoryDeleteError(caught instanceof Error ? caught.message : "Could not delete category.");
    } finally {
      setDeletingCategory(false);
    }
  }

  const operationalAlerts = [
    { id: "delivery", label: "Pending Delivery", count: overview?.pending_delivery ?? 0, description: "Orders need fulfillment", view: "Pending Delivery" as View },
    { id: "deposits", label: "Deposits", count: overview?.open_deposits ?? 0, description: "Invoices awaiting confirmation", view: "Deposits" as View },
    { id: "inventory", label: "Inventory", count: overview?.low_stock_products ?? 0, description: "Products below stock threshold", view: "Inventory" as View },
    { id: "replacements", label: "Replacements", count: overview?.open_replacements ?? 0, description: "Requests awaiting review", view: "Replacements" as View },
  ];
  const unreadAlertCount = operationalAlerts.reduce((sum, alert) => sum + Math.max(0, alert.count - (readAlerts[alert.id] ?? 0)), 0);
  function markAlertRead(id: string, count: number) {
    const next = { ...readAlerts, [id]: count };
    setReadAlerts(next);
    window.localStorage.setItem("nova-admin-read-alerts", JSON.stringify(next));
  }
  function markAllAlertsRead() {
    const next = { ...readAlerts, ...Object.fromEntries(operationalAlerts.map((alert) => [alert.id, alert.count])) };
    setReadAlerts(next);
    window.localStorage.setItem("nova-admin-read-alerts", JSON.stringify(next));
  }

  function chooseProductEmoji(target: "product" | "restock", choice: EmojiSticker) {
    setProductDraft((current) => target === "product"
      ? { ...current, emoji: choice.emoji || "✨", emoji_id: choice.id }
      : { ...current, restock_emoji: choice.emoji || "✅", restock_emoji_id: choice.id });
    setActiveProductEmojiPicker(null);
  }

  function renderProductEmojiPicker(target: "product" | "restock") {
    if (activeProductEmojiPicker !== target) return null;
    return <div className="emoji-picker"><div className="form-columns"><label>Pack<select value={emojiPack} onChange={(event) => void loadProductEmojiPack(event.target.value, target)}><option value="FinanceEmoji">FinanceEmoji</option><option value="RestrictedEmoji">RestrictedEmoji</option><option value="AkundingBrandLogos_by_Akunding_store_bot">Akunding Brand Logos</option><option value="ADROITPACKE">ADROITPACKE</option><option value="IconsPack3">IconsPack3</option><option value="tgiosicons">TG iOS icons</option><option value="foxford_edu_emoji">Foxford Education</option><option value="SberCX_emoji">SberCX</option><option value="TONEmoji">TONEmoji</option></select></label><label>Filter icons<input value={emojiQuery} onChange={(event) => setEmojiQuery(event.target.value)} placeholder="Search emoji or ID" /></label></div>
      {loadingEmoji ? <p className="emoji-picker-state">Loading custom emoji from Telegram…</p> : <><p className="emoji-picker-state">Choose an icon for this product</p><div className="emoji-choice-grid">{emojiChoices.filter((choice, index) => !emojiQuery || choice.emoji.includes(emojiQuery) || String(index + 1).includes(emojiQuery) || choice.id.includes(emojiQuery)).slice(0, 96).map((choice) => { const index = emojiChoices.indexOf(choice); return <button type="button" key={`${choice.id}-${index}`} title={`${choice.emoji} · ${choice.id}`} onClick={() => chooseProductEmoji(target, choice)}><span>{choice.emoji}</span><small>{choice.animated ? "ANIMATED" : choice.video ? "VIDEO" : "CUSTOM"} · {index + 1}</small></button>; })}</div></>}
    </div>;
  }

  if (checkingSession) return <div className="boot-screen"><div className="brand-mark">N</div><span>Opening Nova operations…</span></div>;

  if (!authenticated) return <main className="login-screen">
    <div className="login-glow" />
    <section className="login-card">
      <div className="brand-lockup"><div className="brand-mark">N</div><div><strong>NOVA</strong><span>KEYS / OPERATIONS</span></div></div>
      <p className="eyebrow">STAFF ACCESS</p>
      <h1>Your store,<br /><em>in clear view.</em></h1>
      <p className="login-copy">Sign in to review deposits, trace on-chain payments, and check your live catalog.</p>
      <form onSubmit={signIn} className="login-form">
        <label htmlFor="admin-token">Admin API token</label>
        <input id="admin-token" type="password" autoComplete="current-password" value={token}
          onChange={(event) => setToken(event.target.value)} placeholder="Paste ADMIN_API_TOKEN from .env" required />
        {loginError && <p className="form-error">{loginError}</p>}
        <button className="primary-button" type="submit">Open dashboard <span>↗</span></button>
      </form>
      <p className="secure-note"><span>●</span> Token stays in a secure, HTTP-only session cookie.</p>
    </section>
    <div className="login-foot">NOVA KEYS <span>·</span> STORE OPERATIONS</div>
  </main>;

  const currentDate = new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric" }).format(new Date());

  return <div className="admin-shell">
    <aside className="sidebar">
      <div className="brand-lockup sidebar-brand"><div className="brand-mark">N</div><div><strong>NOVA</strong><span>KEYS / OPERATIONS</span></div></div>
      <div className="nav-label">WORKSPACE</div>
      <nav className="side-nav" aria-label="Admin sections">
        <button className={view === "Overview" ? "nav-item active" : "nav-item"} onClick={() => navigate("Overview")}><span className="nav-icon">◫</span>Overview</button>
        {[{ title: "COMMERCE", links: [["Orders", "🧾"], ["Pending Delivery", "🚚"], ["Products", "📦"], ["Categories", "🗂"], ["Inventory", "▦"]] },
          { title: "CUSTOMERS", links: [["Customers", "👥"], ["Replacements", "♻"], ["Customer Tiers", "🏆"]] },
          { title: "FINANCE", links: [["Deposits", "↗"], ["Wallet Transactions", "💳"]] },
          { title: "MARKETING", links: [["Coupons", "🎟"], ["Broadcasts", "📢"]] },
          { title: "ANALYTICS", links: [["Reports", "📈"]] },
          { title: "SYSTEM", links: [["Bot Studio", "✦"], ["Admins & Roles", "👮"], ["Audit Logs", "📋"], ["Settings", "⚙"]] }].map((group) => <div className="nav-group" key={group.title}>
          <div className="nav-label">{group.title}</div>{group.links.map(([item, icon]) => <button key={item} className={view === item ? "nav-item active" : "nav-item"}
            onClick={() => item === "Bot Studio" ? void openBotStudio() : item === "Orders" || item === "Pending Delivery" ? void openOrders(item === "Pending Delivery") : item === "Customers" || item === "Wallet Transactions" ? void openFinancePage(item) : navigate(item as View)}>
            <span className="nav-icon">{icon}</span>{item}{item === "Deposits" && overview && <span className="nav-count">{overview.open_deposits}</span>}{item === "Pending Delivery" && overview && <span className="nav-count">{overview.pending_delivery}</span>}
          </button>)}</div>)}
      </nav>
      <div className="sidebar-bottom"><div className="secure-badge"><span>●</span><div><strong>Private workspace</strong><small>Authenticated session</small></div></div>
        <button className="signout-button" onClick={signOut}>↪ <span>Sign out</span></button></div>
    </aside>

    <main className="main-content">
      <header className="page-header">
        <div><p className="eyebrow">STORE OPERATIONS <span>·</span> {currentDate.toUpperCase()}</p><h1>{view}<span className="title-period">.</span></h1></div>
        <div className="header-actions"><button className="connection health-link" onClick={() => navigate("Health")}><i /> System health</button>
          <label className="global-search"><span>⌕</span><input aria-label="Global search" placeholder="Search orders, customers, products" value={globalSearch} onChange={(event) => setGlobalSearch(event.target.value)} /></label>
          <button className="notification-button" aria-label={`Notifications${unreadAlertCount ? `, ${unreadAlertCount} unread` : ""}`} onClick={() => setNotificationsOpen(!notificationsOpen)}>♧{unreadAlertCount > 0 && <span>{unreadAlertCount}</span>}</button>
          <button className="refresh-button" onClick={() => void loadDashboard()} disabled={loading}>{loading ? "Refreshing…" : "↻ Refresh"}</button>
          <button className="avatar" onClick={() => setProfileOpen(!profileOpen)} aria-label="Admin profile">NK</button>
        </div>
      </header>

      {notificationsOpen && <section className="header-popover notifications-popover"><div className="panel-heading"><div><p className="eyebrow">OPERATIONS ALERTS</p><h3>Notifications</h3></div><div className="notification-heading-actions"><button className="mark-all-read" onClick={markAllAlertsRead} disabled={unreadAlertCount === 0}>Mark all as read</button><button className="modal-close" onClick={() => setNotificationsOpen(false)} aria-label="Close notifications">×</button></div></div>{operationalAlerts.map((alert) => { const unread = alert.count > (readAlerts[alert.id] ?? 0); return <div className={`notification-item${unread ? " unread" : ""}`} key={alert.id}><button className="notification-open" onClick={() => { markAlertRead(alert.id, alert.count); setNotificationsOpen(false); if (alert.view === "Pending Delivery") void openOrders(true); else navigate(alert.view); }}><strong>{alert.count} · {alert.label}</strong><small>{alert.description}</small></button><button className="notification-read" onClick={() => markAlertRead(alert.id, alert.count)} disabled={!unread}>{unread ? "Mark read" : "Read"}</button></div>; })}{unreadAlertCount === 0 && <p className="notification-empty">You’re all caught up.</p>}</section>}
      {profileOpen && <section className="header-popover profile-popover"><div><strong>Nova Keys owner</strong><small>Owner session · authenticated API key</small></div><button onClick={() => { setProfileOpen(false); navigate("Settings"); }}>Account & security settings</button><button className="signout-button" onClick={() => void signOut()}>↪ Sign out</button></section>}

      {searchResults && <section className="global-search-results" aria-label="Search results"><button className="modal-close search-close" onClick={() => { setGlobalSearch(""); setSearchResults(null); }}>×</button>{(["orders", "customers", "products"] as const).flatMap((kind) => searchResults[kind].map((result) => <button key={`${kind}-${result.id}`} onClick={() => { if (kind === "orders") { navigate("Orders"); void openOrderDetail({ id: result.id } as AdminOrder); } else if (kind === "customers") { void openFinancePage("Customers"); } else navigate("Products"); setGlobalSearch(""); setSearchResults(null); }}><small>{kind.slice(0, -1)}</small><strong>{result.label}</strong><span>{kind === "orders" ? result.status : kind === "customers" ? `Telegram ${result.telegram_id}` : money(result.price ?? 0)}</span></button>))}{!searchResults.orders.length && !searchResults.customers.length && !searchResults.products.length && <p className="empty-state">No matching records.</p>}</section>}

      {error && <div className="error-banner"><span>{error}</span><button onClick={() => setError("")}>Dismiss</button></div>}

      {view === "Overview" && <>
        <section className="welcome-row"><div><h2>Good to have you back.</h2><p>A live snapshot of your store, wallets, and customer activity.</p></div>
          <button className="text-button" onClick={() => navigate("Deposits")}>Review deposits <span>→</span></button></section>
        <section className="stats-grid">
          <article className="stat-card stat-highlight"><div className="stat-top"><span>SALES TODAY</span><span className="stat-icon">↗</span></div><strong>{money(overview?.gross_sales_today ?? 0)}</strong><small>Fulfilled and paid orders</small></article>
          <article className="stat-card"><div className="stat-top"><span>OPEN DEPOSITS</span><span className="stat-icon">◷</span></div><strong>{overview?.open_deposits ?? "—"}</strong><small>Waiting for chain payment</small></article>
          <article className="stat-card"><div className="stat-top"><span>CONFIRMED DEPOSITS</span><span className="stat-icon">✓</span></div><strong>{overview?.credited_deposits ?? "—"}</strong><small>Credited to customer wallets</small></article>
          <article className="stat-card"><div className="stat-top"><span>CUSTOMERS</span><span className="stat-icon">◎</span></div><strong>{overview?.customers ?? "—"}</strong><small>Registered Telegram accounts</small></article>
          <article className="stat-card"><div className="stat-top"><span>REVENUE · 7 DAYS</span><span className="stat-icon">↗</span></div><strong>{money(overview?.gross_sales_7d ?? 0)}</strong><small>Paid and awaiting delivery</small></article>
          <article className="stat-card"><div className="stat-top"><span>REVENUE · MONTH</span><span className="stat-icon">◷</span></div><strong>{money(overview?.gross_sales_month ?? 0)}</strong><small>{overview?.orders_month ?? 0} orders this month</small></article>
          <article className="stat-card"><div className="stat-top"><span>TOTAL REVENUE</span><span className="stat-icon">$</span></div><strong>{money(overview?.gross_sales_total ?? 0)}</strong><small>All paid orders</small></article>
          <article className="stat-card"><div className="stat-top"><span>AVERAGE ORDER</span><span className="stat-icon">◉</span></div><strong>{money(overview?.average_order_value ?? 0)}</strong><small>Last seven days</small></article>
          <article className="stat-card"><div className="stat-top"><span>NEW CUSTOMERS</span><span className="stat-icon">＋</span></div><strong>{overview?.new_customers_today ?? 0}</strong><small>Today</small></article>
          <article className="stat-card"><div className="stat-top"><span>PENDING DELIVERY</span><span className="stat-icon">🚚</span></div><strong>{overview?.pending_delivery ?? 0}</strong><small>Require admin action</small></article>
          <article className="stat-card"><div className="stat-top"><span>LOW STOCK</span><span className="stat-icon">▦</span></div><strong>{overview?.low_stock_products ?? 0}</strong><small>Automatic delivery products</small></article>
          <article className="stat-card"><div className="stat-top"><span>OPEN REPLACEMENTS</span><span className="stat-icon">♻</span></div><strong>{overview?.open_replacements ?? 0}</strong><small>Awaiting resolution</small></article>
        </section>
        <section className="overview-chart-grid"><OverviewChart title="Revenue · 7 days" data={(overview?.revenue_chart ?? []) as unknown as Record<string, string | number>[]} categoryKey="date" valueKey="revenue" series /><OverviewChart title="Orders · 7 days" data={(overview?.orders_chart ?? []) as unknown as Record<string, string | number>[]} categoryKey="date" valueKey="orders" series /><OverviewChart title="Deposits · 7 days" data={(overview?.deposits_chart ?? []) as unknown as Record<string, string | number>[]} categoryKey="date" valueKey="deposits" series /><OverviewChart title="New customers · 7 days" data={(overview?.customers_chart ?? []) as unknown as Record<string, string | number>[]} categoryKey="date" valueKey="customers" series /><OverviewChart title="Sales by category" data={(overview?.category_sales ?? []) as unknown as Record<string, string | number>[]} categoryKey="category" valueKey="revenue" /><OverviewChart title="Top products" data={(overview?.product_sales ?? []) as unknown as Record<string, string | number>[]} categoryKey="product" valueKey="quantity" /><OverviewChart title="Delivery split" data={(overview?.delivery_split ?? []) as unknown as Record<string, string | number>[]} categoryKey="method" valueKey="quantity" /><OverviewChart title="Payment methods" data={(overview?.payment_split ?? []) as unknown as Record<string, string | number>[]} categoryKey="asset" valueKey="count" /><OverviewChart title="Customer tiers" data={(overview?.tier_distribution ?? []) as unknown as Record<string, string | number>[]} categoryKey="tier" valueKey="customers" /></section>
        <section className="content-grid">
          <article className="panel activity-panel"><div className="panel-heading"><div><p className="eyebrow">PAYMENT MONITOR</p><h2>Recent deposits</h2></div><button className="text-button" onClick={() => navigate("Deposits")}>All deposits →</button></div>
            <div className="mini-list">{payments.slice(0, 5).map((payment) => <div className="mini-row" key={payment.id}><div className="mini-symbol">{payment.status === "CREDITED" ? "✓" : "↗"}</div><div className="mini-main"><strong>{payment.code}</strong><small>{payment.customer.username ? `@${payment.customer.username}` : `Telegram ${payment.customer.telegram_id}`}</small></div><div className="mini-value"><strong>{money(payment.credit_amount)}</strong><Status value={payment.status} /></div></div>)}
              {!payments.length && <p className="empty-state">No deposit invoices yet.</p>}</div>
          </article>
          <article className="panel side-summary"><p className="eyebrow">FULFILLMENT</p><h2>Order queue</h2><div className="queue-number">{overview?.pending_delivery ?? "—"}</div><p>orders need an admin delivery</p><div className="summary-divider" /><div className="summary-line"><span>Orders today</span><strong>{overview?.orders_today ?? "—"}</strong></div><div className="summary-line"><span>Live catalog</span><strong>{products.length} products</strong></div>
            <button className="summary-link" onClick={() => navigate("Products")}>Manage products <span>→</span></button></article>
        </section>
      </>}

      {view === "Deposits" && <section className="panel deposits-panel"><div className="panel-heading deposits-heading"><div><p className="eyebrow">ON-CHAIN LEDGER</p><h2>Deposit invoices</h2><p className="panel-subtitle">Every invoice paired with its observed transfer and confirmation count.</p></div><div className="deposits-heading-actions"><div className="ledger-count">{paymentsTotal} <span>records</span></div><button className="primary-button compact" onClick={() => void requestAllDepositSweeps()} disabled={sweepingAllDeposits}>{sweepingAllDeposits ? "Queueing sweeps…" : "Sweep all wallets"}</button></div></div>
        {sweepBatchNotice && <p className="sweep-batch-notice" role="status">{sweepBatchNotice}</p>}
        <section className="bnb-recovery-panel" aria-label="Native BNB recovery">
          <div className="bnb-recovery-heading"><div><strong>Recover mistakenly sent BNB</strong><small>Enter the confirmed native BNB transaction hash. The sweep sends available BNB from that customer deposit address to the configured treasury wallet, minus fees.</small></div><button className="refresh-button" type="button" onClick={() => void refreshBnbRecoveries().catch((caught) => setError(caught instanceof Error ? caught.message : "Could not refresh BNB recovery sweeps."))}>Refresh</button></div>
          <form className="bnb-recovery-form" onSubmit={(event) => void requestBnbRecovery(event)}><input required maxLength={66} minLength={66} pattern="0x[a-fA-F0-9]{64}" value={bnbRecoveryHash} onChange={(event) => setBnbRecoveryHash(event.target.value.trim())} placeholder="0x… transaction hash" aria-label="BNB transfer transaction hash" /><button className="primary-button compact" type="submit" disabled={savingBnbRecovery}>{savingBnbRecovery ? "Queueing…" : "Recover BNB"}</button></form>
          {bnbRecoveryNotice && <p className="sweep-batch-notice" role="status">{bnbRecoveryNotice}</p>}
          <div className="bnb-recovery-list">{bnbRecoveryJobs.map((job) => <article className="bnb-recovery-row" key={job.id}><div><strong>{job.customer}</strong><small>{job.amount_bnb} BNB · {job.address}</small><a href={`https://bscscan.com/tx/${job.source_tx_hash}`} target="_blank" rel="noreferrer">Payment transaction</a></div><div><Status value={job.status} />{job.error && <small>{job.error}</small>}{job.transfer_tx_hash && <a href={`https://bscscan.com/tx/${job.transfer_tx_hash}`} target="_blank" rel="noreferrer">Recovery transaction</a>}</div></article>)}{!bnbRecoveryJobs.length && <small className="bnb-recovery-empty">No BNB recovery sweeps yet.</small>}</div>
        </section>
        <div className="ledger-toolbar"><label className="search-field"><span>⌕</span><input value={paymentQuery} onChange={(event) => { setPaymentQuery(event.target.value); setPaymentPage(0); }} placeholder="Search invoice, customer, Telegram ID, or transaction hash" aria-label="Search deposit records" /></label><span className="results-label">{paymentsTotal ? `${paymentPage * 20 + 1}–${Math.min((paymentPage + 1) * 20, paymentsTotal)} of ${paymentsTotal}` : "0 records"}</span></div>
        <div className="payment-list">{payments.map((payment) => <article className="payment-card" key={payment.id}>
          <div className="payment-main-row"><div className="invoice-symbol">{payment.status === "CREDITED" ? "✓" : "₿"}</div><div className="invoice-identity"><div className="invoice-title"><button className="plain-link" onClick={() => void openPaymentDetail(payment)}><strong>{payment.code}</strong></button><Status value={payment.status} /></div><span>{payment.customer.name}{payment.customer.username ? ` · @${payment.customer.username}` : ` · Telegram ${payment.customer.telegram_id}`}</span></div>
            <div className="payment-amount"><strong>{money(payment.credit_amount)}</strong><span>{payment.kind === "deposit" ? "Received" : "Requested"} {payment.expected_amount} {payment.asset}</span></div><div className="payment-time"><span>CREATED</span><strong>{date(payment.created_at)}</strong></div>
          </div>
          <div className="payment-detail-row"><div className="detail-block"><span>NETWORK</span><strong>{payment.network} · {payment.asset}</strong></div><div className="detail-block"><span>RECEIVING WALLET</span><strong className="mono">{payment.receiver}</strong></div><div className="detail-block"><span>{payment.kind === "deposit" ? "RECEIVED" : "EXPIRES"}</span><strong>{date(payment.kind === "deposit" ? payment.created_at : payment.expires_at)}</strong></div><div className="detail-block"><span>TRANSFER</span><strong>{payment.transactions.length ? `${payment.transactions.length} observed` : "Not detected yet"}</strong></div></div>
          {payment.kind === "deposit" && payment.deposit_address_id && <div className="sweep-control"><span>Automatic USDT sweep at $10 · {payment.sweep ? `Latest ${payment.sweep.asset ?? "USDT"} sweep: ${payment.sweep.status}${payment.sweep.error ? ` · ${payment.sweep.error}` : ""}${payment.sweep.gas_returned_amount && Number(payment.sweep.gas_returned_amount) > 0 ? ` · Returned ${payment.sweep.gas_returned_amount} BNB` : ""}` : "No sweep yet"}</span></div>}
          {payment.transactions.length > 0 ? <div className="transaction-list">{payment.transactions.map((transaction) => <div className="transaction-row" key={transaction.hash}><div><span className="tx-label">TRANSACTION HASH</span><a href={`https://bscscan.com/tx/${transaction.hash}`} target="_blank" rel="noreferrer" className="tx-hash">{transaction.hash}</a></div><div className="tx-confirmations"><strong>{transaction.confirmations}</strong><span>confirmations</span></div><div className="tx-amount"><strong>{transaction.amount} {payment.asset}</strong><span>Block {transaction.block_number}</span></div><button className="copy-button" onClick={() => void copy(transaction.hash, transaction.hash)}>{copied === transaction.hash ? "Copied" : "Copy hash"}</button></div>)}</div>
            : <div className="waiting-row"><span className="waiting-dot" /> Waiting for an exact transfer to be found on BNB Smart Chain.</div>}
        </article>)}{!payments.length && <div className="empty-state large">{paymentSearch ? "No deposit records match this search." : "No deposit invoices have been created yet."}</div>}</div>
        {paymentsTotal > 20 && <div className="pagination"><span>Page {paymentPage + 1} of {Math.ceil(paymentsTotal / 20)}</span><div><button disabled={paymentPage === 0 || loading} onClick={() => setPaymentPage((page) => page - 1)}>← Previous</button><button disabled={(paymentPage + 1) * 20 >= paymentsTotal || loading} onClick={() => setPaymentPage((page) => page + 1)}>Next →</button></div></div>}
      </section>}

      {(view === "Orders" || view === "Pending Delivery") && <section className="panel deposits-panel"><div className="panel-heading deposits-heading"><div><p className="eyebrow">COMMERCE OPERATIONS</p><h2>{view === "Orders" ? "Orders" : "Pending delivery"}</h2><p className="panel-subtitle">Live order records from the store database. Delivery confirms the order and sends the customer a Telegram message.</p></div><div className="ledger-count">{ordersTotal} <span>orders</span></div></div>
        <div className="ledger-toolbar"><label className="search-field"><span>⌕</span><input aria-label="Search orders" placeholder="Order code, customer, Telegram ID, product" value={orderSearch} onChange={(event) => setOrderSearch(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") void openOrders(view === "Pending Delivery", orderSearch, orderStatus, 0); }} /></label>{view === "Orders" && <select aria-label="Filter order status" value={orderStatus} onChange={(event) => { setOrderStatus(event.target.value); void openOrders(false, orderSearch, event.target.value, 0); }}><option value="">All statuses</option>{["PAID_AWAITING_ADMIN", "FULFILLED", "CANCELLED", "REFUNDED"].map((status) => <option key={status} value={status}>{status.replaceAll("_", " ")}</option>)}</select>}<button className="refresh-button" onClick={() => void openOrders(view === "Pending Delivery", orderSearch, orderStatus, 0)}>Search</button></div>
        <div className="payment-list">{orders.map((order) => <article className="payment-card" key={order.id}><div className="payment-main-row"><div className="invoice-symbol">▣</div><div className="invoice-identity"><div className="invoice-title"><button className="plain-link" onClick={() => void openOrderDetail(order)}><strong>{order.code}</strong></button><Status value={order.status} /></div><span>{order.customer.name}{order.customer.username ? ` · @${order.customer.username}` : ` · Telegram ${order.customer.telegram_id}`}</span></div><div className="payment-amount"><strong>{money(order.total)}</strong><span>{order.items.map((item) => `${item.name} ×${item.quantity}`).join(" · ")}</span></div><div className="payment-time"><span>CREATED</span><strong>{date(order.created_at)}</strong></div><button className="edit-button" onClick={() => void openOrderDetail(order)}>Details</button>{view === "Pending Delivery" && <button className="primary-button compact" onClick={() => { setDeliveryOrder(order); setDeliveryContent(""); }}>Deliver</button>}</div></article>)}{!orders.length && <div className="empty-state large">{loading ? "Loading orders…" : view === "Pending Delivery" ? "No orders are waiting for admin delivery." : "No orders have been placed yet."}</div>}</div>
        <div className="ledger-toolbar"><button className="refresh-button" onClick={() => void openOrders(view === "Pending Delivery")}>↻ Refresh orders</button></div>
        {ordersTotal > 25 && <div className="pagination"><span>Page {orderPage + 1} of {Math.ceil(ordersTotal / 25)}</span><div><button disabled={orderPage === 0} onClick={() => void openOrders(view === "Pending Delivery", orderSearch, orderStatus, orderPage - 1)}>← Previous</button><button disabled={(orderPage + 1) * 25 >= ordersTotal} onClick={() => void openOrders(view === "Pending Delivery", orderSearch, orderStatus, orderPage + 1)}>Next →</button></div></div>}
      </section>}

      {view === "Customers" && <section className="panel deposits-panel"><div className="panel-heading deposits-heading"><div><p className="eyebrow">CUSTOMER ACCOUNTS</p><h2>Customers</h2><p className="panel-subtitle">Balances, tier, lifetime spend, and wallet adjustment history.</p></div><div className="ledger-count">{customers.length} <span>customers</span></div></div><form className="wallet-credit-inline" onSubmit={grantWalletByUsername}><div><strong>Credit wallet by username</strong><small>Admin-only credit. The customer must have started the bot.</small></div><div className="wallet-credit-fields"><input required maxLength={64} value={creditUsername} onChange={(event) => setCreditUsername(event.target.value)} placeholder="Telegram username" aria-label="Telegram username" /><input required type="number" min="0.01" step="0.01" value={creditAmount} onChange={(event) => setCreditAmount(event.target.value)} placeholder="Amount USD" aria-label="Credit amount in USD" /><input required minLength={3} maxLength={100} value={creditReason} onChange={(event) => setCreditReason(event.target.value)} placeholder="Reason" aria-label="Credit reason" /><button className="primary-button compact" disabled={loading}>{loading ? "Posting…" : "Credit wallet"}</button></div>{walletCreditNotice && <small className="wallet-credit-notice" role="status">{walletCreditNotice}</small>}</form><div className="payment-list">{customers.map((customer) => <article className="payment-card" key={customer.id}><div className="payment-main-row"><div className="invoice-symbol">◎</div><div className="invoice-identity"><div className="invoice-title"><button className="plain-link" onClick={() => void openCustomerDetail(customer)}><strong>{customer.name}</strong></button><span className="status">{customer.tier}</span></div><span>{customer.username ? `@${customer.username} · ` : ""}Telegram {customer.telegram_id}</span></div><div className="payment-amount"><strong>{money(customer.balance)}</strong><span>Wallet balance</span></div><div className="payment-time"><span>LIFETIME SPEND</span><strong>{money(customer.lifetime_spend)}</strong></div><button className="edit-button" onClick={() => void openCustomerDetail(customer)}>Details</button><button className="edit-button" onClick={() => { setAdjustCustomer(customer); setAdjustmentAmount(""); setAdjustmentReason(""); }}>Adjust wallet</button></div></article>)}{!customers.length && <div className="empty-state large">{loading ? "Loading customers…" : "No customer accounts found."}</div>}</div></section>}
      {view === "Wallet Transactions" && <section className="panel deposits-panel"><div className="panel-heading deposits-heading"><div><p className="eyebrow">WALLET LEDGER</p><h2>Wallet transactions</h2><p className="panel-subtitle">Immutable ledger entries and resulting balances.</p></div><div className="ledger-count">{walletTransactions.length} <span>transactions</span></div></div><div className="payment-list">{walletTransactions.map((tx) => <article className="payment-card" key={tx.id}><div className="payment-main-row"><div className="invoice-symbol">↕</div><div className="invoice-identity"><div className="invoice-title"><strong>{tx.customer}</strong><span className="status">{tx.kind.replaceAll("_", " ")}</span></div><span>Telegram {tx.telegram_id} · {tx.reference}</span></div><div className="payment-amount"><strong>{money(tx.amount)}</strong><span>Balance after {money(tx.balance_after)}</span></div><div className="payment-time"><span>POSTED</span><strong>{date(tx.created_at)}</strong></div></div></article>)}{!walletTransactions.length && <div className="empty-state large">{loading ? "Loading ledger…" : "No wallet transactions found."}</div>}</div></section>}

      {view === "Products" && <section className="panel catalog-panel"><div className="panel-heading"><div><p className="eyebrow">STORE INVENTORY</p><h2>Products</h2><p className="panel-subtitle">Create products, set prices, and manage the details shown in your Telegram shop.</p></div><div className="catalog-actions"><span className="ledger-count">{products.length} <span>products</span></span><button className="secondary-button compact" onClick={() => setCategoryFormOpen(true)}>＋ Category</button><button className="primary-button compact" onClick={openNewProduct}>＋ Add product</button></div></div>
        <div className="product-table-head"><span>PRODUCT</span><span>DELIVERY</span><span>AVAILABLE STOCK</span><span>PRICE</span><span /></div>
        <div className="catalog-list">{products.map((product) => { const category = categories.find((item) => item.id === product.category_id); return <div className="catalog-row" key={product.id}><div className="catalog-icon">{product.emoji || "✨"}</div><div className="catalog-name"><strong>{product.name} {!product.is_active && <span className="status status-expired">Disabled</span>}</strong><small>{category ? `${categoryIconPreview(category.emoji)} ${category.name} · ` : ""}{product.description || "No description"} · {(product.bulk_prices ?? []).length} bulk tiers · {warrantyDisplay(product.warranty_days)}</small></div><span className="catalog-mode">{product.delivery_mode === "AUTO" ? "Automatic" : "Admin delivery"}</span><span className={product.inventory_count > 0 ? "stock-count in-stock" : "stock-count"}>{product.delivery_mode === "AUTO" ? product.inventory_count : "—"}</span><strong>{money(product.price)}</strong><div className="product-actions"><button className="edit-button" onClick={() => openEditProduct(product)}>Edit</button><button className="edit-button" onClick={() => { setEditingProductId(null); setProductDraft({ category_id: product.category_id ?? "", name: `Copy of ${product.name}`, emoji: product.emoji || "✨", emoji_id: product.emoji_id || "", restock_emoji: product.restock_emoji || "✅", restock_emoji_id: product.restock_emoji_id || "", description: product.description, announcement_message: product.announcement_message ?? "", restock_message: product.restock_message ?? "", delivery_instructions: product.delivery_instructions ?? "", price: product.price, delivery_mode: product.delivery_mode, ...warrantyDraft(product.warranty_days), warranty_original_days: product.warranty_days }); setProductBulkPrices((product.bulk_prices ?? []).map((tier) => ({ min_quantity: String(tier.min_quantity), unit_price: tier.unit_price }))); setProductFormOpen(true); }}>Duplicate</button>{product.delivery_mode === "AUTO" && <button className="edit-button stock-action" onClick={() => openStock(product)}>Stock</button>}<button className="edit-button" onClick={() => void toggleProduct(product)}>{product.is_active ? "Disable" : "Enable"}</button><button className="edit-button delete-button" onClick={() => { setProductDeleteError(""); setProductToDelete(product); }}>Delete</button></div></div>; })}{!products.length && <p className="empty-state">No products yet. Add your first product to start building the catalog.</p>}</div>
      </section>}
      {view === "Categories" && <section className="panel catalog-panel"><div className="panel-heading"><div><p className="eyebrow">PRODUCT ORGANIZATION</p><h2>Categories</h2><p className="panel-subtitle">Organize the products shown in the Telegram shop.</p></div><button className="primary-button compact" onClick={() => { setEditingCategoryId(null); setCategoryName(""); setCategoryEmoji("🛍"); setCategoryFormOpen(true); }}>＋ Add category</button></div><div className="catalog-list">{categories.map((category) => { const productCount = products.filter((product) => product.category_id === category.id).length; return <div className="catalog-row category-row" key={category.id}><div className="catalog-icon" title={/^:?[0-9]{1,32}:?$/.test(category.emoji.trim()) ? `Telegram custom emoji ${category.emoji}` : undefined}>{categoryIconPreview(category.emoji)}</div><div className="catalog-name"><strong>{category.name} {category.is_active === false && <span className="status status-expired">Disabled</span>}</strong><small>{productCount} products</small></div><button className="edit-button" onClick={() => { setEditingCategoryId(category.id); setCategoryName(category.name); setCategoryEmoji(category.emoji); setCategoryFormOpen(true); }}>Edit</button><button className="edit-button" onClick={() => void setCategoryActive(category)}>{category.is_active === false ? "Enable" : "Disable"}</button><button className="edit-button" onClick={() => navigate("Products")}>View products</button><button className="edit-button delete-button" disabled={productCount > 0} title={productCount ? "Move or delete this category’s products first" : "Delete empty category"} onClick={() => { setCategoryDeleteError(""); setCategoryToDelete(category); }}>Delete</button></div>; })}{!categories.length && <p className="empty-state large">No categories yet. Add a category to organize products.</p>}</div></section>}
      {view === "Inventory" && <section className="panel catalog-panel"><div className="panel-heading"><div><p className="eyebrow">STOCK CONTROL</p><h2>Inventory</h2><p className="panel-subtitle">Available encrypted stock for automatic delivery products.</p></div><button className="refresh-button" onClick={() => void loadDashboard()}>↻ Refresh inventory</button></div><div className="catalog-list">{products.filter((product) => product.delivery_mode === "AUTO").map((product) => <div className="catalog-row inventory-row" key={product.id}><div className="catalog-icon">▦</div><div className="catalog-name"><strong>{product.name}</strong><small>Available stock is encrypted at rest · duplicate imports are skipped</small></div><span className={product.inventory_count > 0 ? "stock-count in-stock" : "stock-count"}>{product.inventory_count} available</span><button className="edit-button stock-action" onClick={() => openStock(product)}>Bulk add stock</button></div>)}{!products.some((product) => product.delivery_mode === "AUTO") && <p className="empty-state large">There are no automatic delivery products to stock.</p>}</div></section>}
      {view === "Health" && <ResourceWorkspace section="Health" />}
      {["Coupons", "Broadcasts", "Replacements", "Customer Tiers", "Audit Logs", "Admins & Roles", "Reports", "Settings"].includes(view) && <ResourceWorkspace section={view} />}
      {view === "Bot Studio" && <section className="bot-studio-page">
        <div className="bot-studio-heading"><div><p className="eyebrow">TELEGRAM EXPERIENCE</p><h2>Bot Studio</h2><p className="panel-subtitle">Shape the welcome screen, animated menu icons, button actions, and layout. Preview changes before saving.</p></div><button className="primary-button compact" onClick={() => void openBotStudio()} disabled={savingBotUi}>↻ Reload settings</button></div>
        {!botUiDraft ? <div className="panel empty-state large">Loading bot settings…</div> : <form id="bot-ui-settings" className="bot-studio-grid" onSubmit={saveBotStudio}>
          <div className="bot-editor-column">
            <section className="panel bot-editor-panel"><div className="panel-heading"><div><p className="eyebrow">WELCOME MESSAGE</p><h3>Text and typography</h3></div><span className="editor-step">01</span></div>
              <label>Shop name<input maxLength={48} value={botUiDraft.brand_name} onChange={(event) => updateBotUI({ brand_name: event.target.value })} /></label>
              <label>Welcome title<input maxLength={120} value={botUiDraft.welcome_title} onChange={(event) => updateBotUI({ welcome_title: event.target.value })} /></label>
              <label>Greeting <small>Use <code>{"{name}"}</code> for the customer’s first name.</small><input maxLength={180} value={botUiDraft.greeting} onChange={(event) => updateBotUI({ greeting: event.target.value })} /></label>
              <label>Intro text<textarea rows={3} maxLength={600} value={botUiDraft.intro} onChange={(event) => updateBotUI({ intro: event.target.value })} /></label>
              <label>Feature lines <small>One line per feature. Keep each line short for Telegram.</small><textarea rows={5} value={botUiDraft.feature_lines.join("\n")} onChange={(event) => updateBotUI({ feature_lines: event.target.value.split(/\r?\n/).slice(0, 10) })} /></label>
              <label>Prompt<input maxLength={180} value={botUiDraft.prompt} onChange={(event) => updateBotUI({ prompt: event.target.value })} /></label>
              <label>Text style<select value={botUiDraft.text_style} onChange={(event) => updateBotUI({ text_style: event.target.value })}><option value="standard">Standard</option><option value="bold">Bold</option><option value="italic">Italic</option><option value="blockquote">Quote block</option></select><small>Telegram controls the font family in each customer’s app; these are the text styles Telegram supports.</small></label>
              <div className="placement-control"><div><strong>Text placement</strong><small>Move sections to change their order in the chat message.</small></div><div className="placement-list">{botUiDraft.text_order.map((block, index) => <div className="placement-row" key={block}><span className="placement-grip">⠿</span><span>{textBlockNames[block] ?? block}</span><div><button type="button" disabled={index === 0} onClick={() => moveTextBlock(index, -1)} aria-label={`Move ${block} up`}>↑</button><button type="button" disabled={index === botUiDraft.text_order.length - 1} onClick={() => moveTextBlock(index, 1)} aria-label={`Move ${block} down`}>↓</button></div></div>)}</div></div>
            </section>

            <section className="panel bot-editor-panel"><div className="panel-heading"><div><p className="eyebrow">MENU CONTROLS</p><h3>Buttons and actions</h3></div><span className="editor-step">02</span></div>
              <label>Buttons in each row<select value={botUiDraft.buttons_per_row} onChange={(event) => updateBotUI({ buttons_per_row: Number(event.target.value) })}><option value={1}>One per row</option><option value={2}>Two per row</option><option value={3}>Three per row</option></select></label>
              <label className="toggle-row"><span><strong>Reply menu below chat bar</strong><small>Show Telegram’s persistent quick menu.</small></span><input type="checkbox" checked={botUiDraft.quick_menu_enabled} onChange={(event) => updateBotUI({ quick_menu_enabled: event.target.checked })} /></label>
              <div className="emoji-pack-links"><strong>Emoji packs</strong><span>Choose a Telegram pack, then browse its custom icons.</span><div><a href="https://t.me/addemoji/FinanceEmoji" target="_blank" rel="noreferrer">Finance</a><a href="https://t.me/addemoji/RestrictedEmoji" target="_blank" rel="noreferrer">Restricted</a><a href="https://t.me/addemoji/AkundingBrandLogos_by_Akunding_store_bot" target="_blank" rel="noreferrer">Brand logos</a><a href="https://t.me/addemoji/ADROITPACKE" target="_blank" rel="noreferrer">Adroit</a><a href="https://t.me/addemoji/IconsPack3" target="_blank" rel="noreferrer">IconsPack3</a><a href="https://t.me/addemoji/tgiosicons" target="_blank" rel="noreferrer">TG iOS</a><a href="https://t.me/addemoji/foxford_edu_emoji" target="_blank" rel="noreferrer">Foxford</a><a href="https://t.me/addemoji/SberCX_emoji" target="_blank" rel="noreferrer">SberCX</a><a href="https://t.me/addemoji/TONEmoji" target="_blank" rel="noreferrer">TON</a></div></div>
              <div className="bot-button-list">{botUiDraft.buttons.map((button, index) => <article className={button.enabled ? "bot-button-editor" : "bot-button-editor disabled"} key={button.id}>
                <header><span className="bot-button-number">{String(index + 1).padStart(2, "0")}</span><strong>{button.label || "Untitled button"}</strong><div className="bot-button-tools"><button type="button" disabled={index === 0} onClick={() => moveBotButton(index, -1)} aria-label="Move button up">↑</button><button type="button" disabled={index === botUiDraft.buttons.length - 1} onClick={() => moveBotButton(index, 1)} aria-label="Move button down">↓</button><button type="button" className="remove-button" onClick={() => removeBotButton(index)} aria-label="Remove button">×</button></div></header>
                <div className="form-columns"><label>Inline button label<input maxLength={64} value={button.label} onChange={(event) => updateBotButton(index, { label: event.target.value })} /></label><label>Quick menu label<input maxLength={64} value={button.quick_label} onChange={(event) => updateBotButton(index, { quick_label: event.target.value })} /></label></div>
                <label>Action<select value={button.action} onChange={(event) => updateBotButton(index, { action: event.target.value })}>{Object.entries(botActionNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
                {button.action === "url" && <label>Link URL<input type="url" value={button.url ?? ""} onChange={(event) => updateBotButton(index, { url: event.target.value })} placeholder="https://example.com" /></label>}
                <div className="form-columns"><label>Emoji preview<input maxLength={16} value={button.emoji} onChange={(event) => updateBotButton(index, { emoji: event.target.value })} placeholder="🛍" /></label><label>Telegram custom emoji ID<small>FinanceEmoji and RestrictedEmoji are animated packs.</small><input required={button.enabled} inputMode="numeric" value={button.emoji_id} onChange={(event) => updateBotButton(index, { emoji_id: event.target.value.replace(/\D/g, "") })} placeholder="Choose one from a pack" /></label></div>
                <button type="button" className="text-button emoji-picker-toggle" onClick={() => activeEmojiButton === index ? setActiveEmojiButton(null) : void loadEmojiPack(emojiPack, index)}>{activeEmojiButton === index ? "Close emoji picker" : "Browse animated emoji packs →"}</button>
                {activeEmojiButton === index && <div className="emoji-picker"><div className="form-columns"><label>Pack<select value={emojiPack} onChange={(event) => void loadEmojiPack(event.target.value, index)}><option value="FinanceEmoji">FinanceEmoji</option><option value="RestrictedEmoji">RestrictedEmoji</option><option value="AkundingBrandLogos_by_Akunding_store_bot">Akunding Brand Logos</option><option value="ADROITPACKE">ADROITPACKE</option><option value="IconsPack3">IconsPack3</option><option value="tgiosicons">TG iOS icons</option><option value="foxford_edu_emoji">Foxford Education</option><option value="SberCX_emoji">SberCX</option><option value="TONEmoji">TONEmoji</option></select></label><label>Filter icons<input value={emojiQuery} onChange={(event) => setEmojiQuery(event.target.value)} placeholder="Search emoji or ID" /></label></div>
                  {loadingEmoji ? <p className="emoji-picker-state">Loading custom emoji from Telegram…</p> : <><p className="emoji-picker-state">{emojiChoices.length} icons loaded · click one to assign it</p><div className="emoji-choice-grid">{emojiChoices.filter((choice, choiceIndex) => !emojiQuery || choice.emoji.includes(emojiQuery) || String(choiceIndex + 1).includes(emojiQuery) || choice.id.includes(emojiQuery)).slice(0, 96).map((choice) => { const choiceIndex = emojiChoices.indexOf(choice); return <button type="button" key={`${choice.id}-${choiceIndex}`} title={`${choice.emoji} · ${choice.id}`} onClick={() => { updateBotButton(index, { emoji: choice.emoji, emoji_id: choice.id }); setActiveEmojiButton(null); }}><span>{choice.emoji}</span><small>{choice.animated ? "ANIMATED" : choice.video ? "VIDEO" : "CUSTOM"} · {choiceIndex + 1}</small></button>; })}</div></>}
                </div>}
                <div className="form-columns"><label>Button color<select value={button.style} onChange={(event) => updateBotButton(index, { style: event.target.value })}><option value="primary">Blue</option><option value="success">Green</option><option value="danger">Red</option><option value="">Telegram default</option></select></label><label className="toggle-row compact-toggle"><span><strong>Visible</strong></span><input type="checkbox" checked={button.enabled} onChange={(event) => updateBotButton(index, { enabled: event.target.checked })} /></label></div>
              </article>)}</div>
              <div className="bot-editor-footer"><button type="button" className="secondary-button compact" onClick={addBotButton} disabled={botUiDraft.buttons.length >= 12}>＋ Add button</button><span>{botUiDraft.buttons.filter((button) => button.enabled).length} enabled</span></div>
            </section>
          </div>

          <aside className="bot-preview-column"><section className="panel bot-preview-panel"><div className="panel-heading"><div><p className="eyebrow">LIVE PREVIEW</p><h3>Customer chat</h3></div><span className="preview-live"><i /> LIVE</span></div>
              <div className="telegram-preview"><div className="preview-topbar"><span>‹</span><div className="preview-avatar">{botUiDraft.brand_name.slice(0, 1) || "N"}</div><div><strong>{botUiDraft.brand_name || "Your shop"}</strong><small>bot</small></div><span className="preview-more">⋮</span></div>
                <div className="preview-chat"><div className={`preview-bubble text-${botUiDraft.text_style}`}>{botUiDraft.text_order.map((block) => {
                  if (block === "title") return <strong className="preview-title" key={block}>{botUiDraft.welcome_title.replaceAll("{brand}", botUiDraft.brand_name)}</strong>;
                  if (block === "greeting") return <span key={block}>{botUiDraft.greeting.replace("{name}", "Kaizen")}</span>;
                  if (block === "intro") return botUiDraft.intro && <span key={block}>{botUiDraft.intro}</span>;
                  if (block === "features") return botUiDraft.feature_lines.length > 0 && <div className="preview-features" key={block}>{botUiDraft.feature_lines.map((line, lineIndex) => <span key={`${line}-${lineIndex}`}>{line}</span>)}</div>;
                  if (block === "prompt") return botUiDraft.prompt && <span key={block}>{botUiDraft.prompt}</span>;
                  return null;
                })}</div>
                  <div className="preview-menu" style={{ gridTemplateColumns: `repeat(${botUiDraft.buttons_per_row}, minmax(0, 1fr))` }}>{botUiDraft.buttons.filter((button) => button.enabled).map((button) => <div className={`preview-menu-button style-${button.style || "default"}`} key={button.id}><span>{button.emoji || "◉"}</span><b>{button.label}</b></div>)}</div>
                  {botUiDraft.quick_menu_enabled && <div className="preview-quick-menu"><span>⌕</span><div>{botUiDraft.buttons.filter((button) => button.enabled && button.action !== "url").slice(0, 3).map((button) => <span key={button.id}>{button.emoji || "◉"} {button.quick_label}</span>)}</div></div>}
                </div><div className="preview-input"><span>Message</span><i>➤</i></div>
              </div>
              <p className="preview-note">Telegram displays animated custom emoji icons from their IDs. This browser preview uses the fallback emoji you chose.</p>
              {botUiNotice && <div className="save-success">✓ {botUiNotice}</div>}
              {error && <div className="form-error bot-form-error">{error}</div>}
              <button className="primary-button save-bot-ui" type="submit" disabled={savingBotUi}>{savingBotUi ? "Saving…" : "Save and apply to bot"} <span>↗</span></button>
            </section></aside>
        </form>}
      </section>}
      {deliveryOrder && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setDeliveryOrder(null); }}><section className="product-modal" role="dialog" aria-modal="true" aria-labelledby="delivery-title"><div className="modal-heading"><div><p className="eyebrow">MANUAL FULFILLMENT</p><h2 id="delivery-title">Deliver {deliveryOrder.code}</h2><p className="panel-subtitle">{deliveryOrder.customer.name} · Telegram {deliveryOrder.customer.telegram_id} · {money(deliveryOrder.total)}</p></div><button className="modal-close" onClick={() => setDeliveryOrder(null)} aria-label="Close">×</button></div><p className="field-hint">{deliveryOrder.items.map((item) => `${item.name} × ${item.quantity}`).join(" · ")}</p><form className="product-form" onSubmit={deliverOrder}><label>Delivery information<textarea rows={7} required maxLength={20000} value={deliveryContent} onChange={(event) => setDeliveryContent(event.target.value)} placeholder="Enter the product or fulfillment details to send to the customer…" /></label><div className="field-hint">This action claims the pending order, records an audit event, and sends this message through the Telegram bot.</div><div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setDeliveryOrder(null)}>Cancel</button><button type="submit" className="primary-button compact" disabled={savingDelivery}>{savingDelivery ? "Sending…" : "Deliver to customer"}</button></div></form></section></div>}
      {selectedOrder && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setSelectedOrder(null); }}><section className="product-modal order-detail-modal" role="dialog" aria-modal="true" aria-labelledby="order-detail-title"><div className="modal-heading"><div><p className="eyebrow">ORDER DETAIL</p><h2 id="order-detail-title">{selectedOrder.code}</h2><Status value={selectedOrder.status} /></div><button className="modal-close" onClick={() => setSelectedOrder(null)}>×</button></div><div className="order-detail-grid"><div><span className="eyebrow">CUSTOMER</span><strong>{selectedOrder.customer.name}</strong><small>{selectedOrder.customer.username ? `@${selectedOrder.customer.username} · ` : ""}Telegram {selectedOrder.customer.telegram_id}</small></div><div><span className="eyebrow">PAYMENT</span><strong>{money(selectedOrder.total)}</strong><small>Subtotal {money(selectedOrder.subtotal)} · Discount {money(selectedOrder.discount)}</small></div><div><span className="eyebrow">ITEMS</span>{selectedOrder.items.map((item, index) => <strong key={`${item.name}-${index}`}>{item.name} × {item.quantity} · {money(Number(item.unit_price) * item.quantity)}</strong>)}</div><div><span className="eyebrow">TIMELINE</span>{selectedOrder.events.map((event, index) => <small key={`${event.type}-${index}`}>{date(event.created_at)} · {event.type.replaceAll("_", " ")}</small>)}</div>{selectedOrder.delivery_content && <div><span className="eyebrow">DELIVERY INFORMATION</span><pre>{selectedOrder.delivery_content}</pre></div>}</div></section></div>}
      {selectedPayment && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setSelectedPayment(null); }}><section className="product-modal order-detail-modal" role="dialog" aria-modal="true" aria-labelledby="deposit-detail-title"><div className="modal-heading"><div><p className="eyebrow">{selectedPayment.kind === "deposit" ? "ON-CHAIN DEPOSIT" : "DEPOSIT INVOICE"}</p><h2 id="deposit-detail-title">{selectedPayment.code}</h2><Status value={selectedPayment.status} /></div><button className="modal-close" onClick={() => setSelectedPayment(null)}>×</button></div><div className="order-detail-grid"><div><span className="eyebrow">CUSTOMER</span><strong>{selectedPayment.customer.name}</strong><small>{selectedPayment.customer.username ? `@${selectedPayment.customer.username} · ` : ""}Telegram {selectedPayment.customer.telegram_id}</small></div><div><span className="eyebrow">{selectedPayment.kind === "deposit" ? "RECEIVED" : "INVOICE"}</span><strong>{selectedPayment.expected_amount} {selectedPayment.asset}</strong><small>{selectedPayment.network} · {selectedPayment.kind === "deposit" ? `credited ${selectedPayment.credit_amount} USDT` : `credits ${money(selectedPayment.credit_amount)} · expires ${date(selectedPayment.expires_at)}`}</small></div><div><span className="eyebrow">WALLET</span><strong>{money(selectedPayment.wallet_balance)}</strong><small>Current customer balance</small></div><div><span className="eyebrow">RECEIVER</span><pre>{selectedPayment.receiver}</pre></div><div><span className="eyebrow">TRANSACTIONS</span>{selectedPayment.transactions.map((tx) => <small key={tx.hash}>{tx.hash} · {tx.amount} · {tx.confirmations} confirmations · block {tx.block_number}</small>)}{!selectedPayment.transactions.length && <small>No transfer observed yet.</small>}</div><div><span className="eyebrow">TIMELINE</span>{selectedPayment.timeline.map((event, index) => <small key={`${event.type}-${index}`}>{date(event.created_at)} · {event.type.replaceAll("_", " ")}{event.confirmations != null ? ` · ${event.confirmations} confirmations` : ""}</small>)}</div></div></section></div>}
      {selectedCustomer && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setSelectedCustomer(null); }}><section className="product-modal order-detail-modal" role="dialog" aria-modal="true" aria-labelledby="customer-detail-title"><div className="modal-heading"><div><p className="eyebrow">CUSTOMER PROFILE</p><h2 id="customer-detail-title">{selectedCustomer.name}</h2><p className="panel-subtitle">{selectedCustomer.username ? `@${selectedCustomer.username} · ` : ""}Telegram {selectedCustomer.telegram_id} · {selectedCustomer.tier}</p></div><button className="modal-close" onClick={() => setSelectedCustomer(null)}>×</button></div><div className="order-detail-grid"><div><span className="eyebrow">WALLET</span><strong>{money(selectedCustomer.balance)}</strong><small>Lifetime spend {money(selectedCustomer.lifetime_spend)}</small></div><div><span className="eyebrow">ORDERS</span>{selectedCustomer.orders.map((row) => <small key={row.id}>{row.code} · {row.status} · {money(row.total)} · {date(row.created_at)}</small>)}{!selectedCustomer.orders.length && <small>No orders yet.</small>}</div><div><span className="eyebrow">DEPOSITS</span>{selectedCustomer.deposits.map((row) => <small key={row.id}>{row.code} · {row.status} · {money(row.amount)} · {date(row.created_at)}</small>)}{!selectedCustomer.deposits.length && <small>No deposits yet.</small>}</div><div><span className="eyebrow">WALLET TRANSACTIONS</span>{selectedCustomer.wallet_transactions.map((row) => <small key={row.id}>{row.kind} · {money(row.amount)} · {row.reference}</small>)}{!selectedCustomer.wallet_transactions.length && <small>No ledger entries yet.</small>}</div></div></section></div>}
      {adjustCustomer && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setAdjustCustomer(null); }}><section className="product-modal" role="dialog" aria-modal="true" aria-labelledby="wallet-adjust-title"><div className="modal-heading"><div><p className="eyebrow">WALLET LEDGER</p><h2 id="wallet-adjust-title">Adjust {adjustCustomer.name}</h2><p className="panel-subtitle">Current balance: {money(adjustCustomer.balance)}</p></div><button className="modal-close" onClick={() => setAdjustCustomer(null)} aria-label="Close">×</button></div><form className="product-form" onSubmit={adjustWallet}><label>Amount (USD)<input required type="number" step="0.01" value={adjustmentAmount} onChange={(event) => setAdjustmentAmount(event.target.value)} placeholder="Use a negative amount to debit" /></label><label>Reason<input required minLength={3} maxLength={240} value={adjustmentReason} onChange={(event) => setAdjustmentReason(event.target.value)} placeholder="Explain this balance change" /></label><div className="field-hint">Posts a wallet ledger entry and audit record. A debit cannot make the balance negative.</div><div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setAdjustCustomer(null)}>Cancel</button><button type="submit" className="primary-button compact" disabled={loading}>{loading ? "Saving…" : "Post adjustment"}</button></div></form></section></div>}
      {categoryToDelete && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !deletingCategory) setCategoryToDelete(null); }}><section className="product-modal delete-modal" role="alertdialog" aria-modal="true" aria-labelledby="category-delete-title" aria-describedby="category-delete-description"><div className="modal-heading"><div><p className="eyebrow">PERMANENT ACTION</p><h2 id="category-delete-title">Delete category?</h2></div><button className="modal-close" onClick={() => setCategoryToDelete(null)} aria-label="Close" disabled={deletingCategory}>×</button></div><p id="category-delete-description" className="delete-copy"><strong>{categoryToDelete.name}</strong> will be permanently removed. Categories with products cannot be deleted; move or delete their products first.</p>{categoryDeleteError && <div className="error-banner" role="alert">{categoryDeleteError}</div>}<div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setCategoryToDelete(null)} disabled={deletingCategory}>Keep category</button><button type="button" className="danger-button" onClick={() => void deleteCategory()} disabled={deletingCategory}>{deletingCategory ? "Deleting…" : "Delete category"}</button></div></section></div>}
      {productToDelete && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !deletingProduct) setProductToDelete(null); }}><section className="product-modal delete-modal" role="alertdialog" aria-modal="true" aria-labelledby="product-delete-title" aria-describedby="product-delete-description"><div className="modal-heading"><div><p className="eyebrow">PERMANENT ACTION</p><h2 id="product-delete-title">Delete product?</h2></div><button className="modal-close" onClick={() => setProductToDelete(null)} aria-label="Close" disabled={deletingProduct}>×</button></div><p id="product-delete-description" className="delete-copy"><strong>{productToDelete.name}</strong> and its remaining inventory will be permanently removed. Products with order history cannot be deleted; disable them to keep their records.</p>{productDeleteError && <div className="error-banner" role="alert">{productDeleteError}</div>}<div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setProductToDelete(null)} disabled={deletingProduct}>Keep product</button><button type="button" className="danger-button" onClick={() => void deleteProduct()} disabled={deletingProduct}>{deletingProduct ? "Deleting…" : "Delete product"}</button></div></section></div>}
      {productFormOpen && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setProductFormOpen(false); }}><section className="product-modal" role="dialog" aria-modal="true" aria-labelledby="product-form-title"><div className="modal-heading"><div><p className="eyebrow">STORE CATALOG</p><h2 id="product-form-title">{editingProductId ? "Edit product" : "Add a product"}</h2></div><button className="modal-close" onClick={() => setProductFormOpen(false)} aria-label="Close">×</button></div><form className="product-form" onSubmit={saveProduct}>
        <label>Product name<input required maxLength={180} value={productDraft.name} onChange={(event) => setProductDraft({ ...productDraft, name: event.target.value })} placeholder="e.g. Premium subscription" /></label>
        <div className="product-emoji-settings"><section><div className="panel-heading"><div><strong>Product icon</strong><p className="field-hint">Shown beside the product in the Telegram shop.</p></div></div><div className="form-columns"><label>Fallback emoji<input maxLength={16} value={productDraft.emoji} onChange={(event) => setProductDraft({ ...productDraft, emoji: event.target.value })} /></label><label>Custom emoji ID<input inputMode="numeric" value={productDraft.emoji_id} onChange={(event) => setProductDraft({ ...productDraft, emoji_id: event.target.value.replace(/\D/g, "") })} placeholder="Optional Telegram ID" /></label></div><button type="button" className="text-button emoji-picker-toggle" onClick={() => activeProductEmojiPicker === "product" ? setActiveProductEmojiPicker(null) : void loadProductEmojiPack(emojiPack, "product")}>{activeProductEmojiPicker === "product" ? "Close icon picker" : "Browse animated emoji packs →"}</button>{renderProductEmojiPicker("product")}</section>
          <section><div className="panel-heading"><div><strong>Restock icon</strong><p className="field-hint">Each product can have its own restock emoji.</p></div></div><div className="form-columns"><label>Fallback emoji<input maxLength={16} value={productDraft.restock_emoji} onChange={(event) => setProductDraft({ ...productDraft, restock_emoji: event.target.value })} /></label><label>Custom emoji ID<input inputMode="numeric" value={productDraft.restock_emoji_id} onChange={(event) => setProductDraft({ ...productDraft, restock_emoji_id: event.target.value.replace(/\D/g, "") })} placeholder="Optional Telegram ID" /></label></div><button type="button" className="text-button emoji-picker-toggle" onClick={() => activeProductEmojiPicker === "restock" ? setActiveProductEmojiPicker(null) : void loadProductEmojiPack(emojiPack, "restock")}>{activeProductEmojiPicker === "restock" ? "Close icon picker" : "Browse animated emoji packs →"}</button>{renderProductEmojiPicker("restock")}</section></div>
        <div className="form-columns"><label>Price (USD)<input required type="number" min="0" step="0.01" value={productDraft.price} onChange={(event) => setProductDraft({ ...productDraft, price: event.target.value })} placeholder="0.00" /></label><label>Category<select value={productDraft.category_id} onChange={(event) => setProductDraft({ ...productDraft, category_id: event.target.value })}><option value="">Uncategorized · show in the product list</option>{categories.filter((category) => category.is_active !== false).map((category) => <option key={category.id} value={category.id}>{categoryIconPreview(category.emoji)} {category.name}</option>)}</select></label></div>
        <div className="bulk-pricing-editor"><div className="bulk-pricing-heading"><strong>Bulk pricing</strong><button type="button" className="edit-button" onClick={() => setProductBulkPrices([...productBulkPrices, { min_quantity: "", unit_price: "" }])}>＋ Add tier</button></div><div className="bulk-price-row"><span>Minimum quantity</span><span>Price each</span><span /></div>{productBulkPrices.map((tier, index) => <div className="bulk-price-row" key={index}><input type="number" min="2" step="1" aria-label="Minimum quantity" value={tier.min_quantity} onChange={(event) => setProductBulkPrices(productBulkPrices.map((current, row) => row === index ? { ...current, min_quantity: event.target.value } : current))} /><input type="number" min="0" step="0.01" aria-label="Bulk unit price" value={tier.unit_price} onChange={(event) => setProductBulkPrices(productBulkPrices.map((current, row) => row === index ? { ...current, unit_price: event.target.value } : current))} /><button type="button" className="edit-button" onClick={() => setProductBulkPrices(productBulkPrices.filter((_, row) => row !== index))}>Remove</button></div>)}{!productBulkPrices.length && <small className="field-hint">No quantity discounts configured.</small>}</div>
        <label>Description<textarea rows={5} maxLength={10000} value={productDraft.description} onChange={(event) => setProductDraft({ ...productDraft, description: event.target.value })} placeholder="Describe what the customer receives…" /></label>
        <div className="panel-heading"><div><strong>Customer announcements</strong><p className="field-hint">Use :emoji_id: in descriptions and announcements for custom Telegram emojis. New product announcements include product details automatically. A restock message replaces the full announcement; leave it blank for the default layout. The Buy button is added automatically.</p></div></div>
        <label>New product announcement<textarea rows={3} maxLength={2800} value={productDraft.announcement_message} onChange={(event) => setProductDraft({ ...productDraft, announcement_message: event.target.value })} placeholder="Optional message shown when this product is announced…" /></label>
        <label>Restock announcement<textarea rows={3} maxLength={2800} value={productDraft.restock_message} onChange={(event) => setProductDraft({ ...productDraft, restock_message: event.target.value })} placeholder="Optional message shown when stock is added…" /></label>
        <p className="field-hint">Restock placeholders: {"{added}"}, {"{warranty}"}, {"{stock}"}, {"{price}"}. Price includes the $ symbol. Descriptions support emoji IDs only.</p>
        <label>Delivery instructions (optional)<textarea rows={6} maxLength={2800} value={productDraft.delivery_instructions} onChange={(event) => setProductDraft({ ...productDraft, delivery_instructions: event.target.value })} placeholder="Steps the customer should follow to redeem or use the product…" /><small className="field-hint">Sent with the product after the order is delivered.</small></label>
        <div className="form-columns"><label>Delivery method<select value={productDraft.delivery_mode} onChange={(event) => setProductDraft({ ...productDraft, delivery_mode: event.target.value })}><option value="MANUAL_ADMIN">Admin delivery</option><option value="AUTO">Automatic inventory</option></select></label><div className="form-columns"><label>Warranty duration<input required type="number" min="0" max={productDraft.warranty_unit === "years" ? "10" : productDraft.warranty_unit === "months" ? "120" : "3650"} step="1" value={productDraft.warranty_value} onChange={(event) => setProductDraft({ ...productDraft, warranty_value: event.target.value, warranty_original_days: null })} /></label><label>Unit<select value={productDraft.warranty_unit} onChange={(event) => setProductDraft({ ...productDraft, warranty_unit: event.target.value as ProductDraft["warranty_unit"], warranty_original_days: null })}><option value="days">Days</option><option value="months">Months</option><option value="years">Years</option></select></label></div></div>
        <div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setProductFormOpen(false)}>Cancel</button><button type="submit" className="primary-button compact" disabled={savingProduct}>{savingProduct ? "Saving…" : editingProductId ? "Save changes" : "Create product"}</button></div>
      </form></section></div>}
      {stockProduct && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !stockItemBusy) setStockProduct(null); }}><section className="product-modal stock-modal" role="dialog" aria-modal="true" aria-labelledby="stock-form-title"><div className="modal-heading"><div><p className="eyebrow">INVENTORY</p><h2 id="stock-form-title">Manage product stock</h2><p className="panel-subtitle">{stockProduct.name} · {stockProduct.inventory_count} available</p></div><button className="modal-close" onClick={() => setStockProduct(null)} aria-label="Close">×</button></div>{stockResult && <div className="stock-success">✓ {stockResult}</div>}<form className="product-form" onSubmit={saveStock}><label>Add stock items<textarea rows={5} required value={stockDraft} onChange={(event) => setStockDraft(event.target.value)} placeholder={"Paste one item per line\n\nExample: account@email.com:password"} /><small className="field-hint">Each line becomes one available delivery. Items are encrypted before storage; duplicate entries are skipped.</small></label><div className="modal-actions"><button type="button" className="cancel-button" onClick={() => void loadStock(stockProduct.id)}>↻ Refresh list</button><button type="submit" className="primary-button compact" disabled={savingStock}>{savingStock ? "Adding…" : "Add stock"}</button></div></form><div className="stock-entry-heading"><h3>Available stock items</h3><span>{stockEntries.length} loaded</span></div>{stockItemError && <div className="error-banner" role="alert">{stockItemError}</div>}<div className="stock-entry-list">{stockEntries.map((item) => <div className="stock-entry" key={item.id}>{stockEditId === item.id ? <><textarea rows={3} value={stockEditValue} onChange={(event) => setStockEditValue(event.target.value)} /><button className="edit-button" disabled={stockItemBusy} onClick={() => void updateStockItem(item)}>Save</button><button className="cancel-button" disabled={stockItemBusy} onClick={() => setStockEditId(null)}>Cancel</button></> : <><pre>{item.value}</pre><button className="edit-button" onClick={() => { setStockEditId(item.id); setStockEditValue(item.value); }}>Edit</button><button className="edit-button delete-button" onClick={() => setStockDeleteId(item.id)}>Delete</button></>}</div>)}{!stockEntries.length && !stockLoading && <p className="empty-state">No available stock items.</p>}{stockLoading && <p className="field-hint">Loading stock…</p>}</div>{stockEntries.length < stockProduct.inventory_count && <button className="edit-button" onClick={() => void loadStock(stockProduct.id, true)} disabled={stockLoading}>Load more</button>}{stockDeleteId && <div className="stock-confirm" role="alertdialog" aria-modal="true"><strong>Delete this stock item?</strong><p>This item will be permanently removed and cannot be delivered.</p><button className="cancel-button" disabled={stockItemBusy} onClick={() => setStockDeleteId(null)}>Keep item</button><button className="danger-button" disabled={stockItemBusy} onClick={() => void deleteStockItem()}>{stockItemBusy ? "Deleting…" : "Delete stock"}</button></div>}<div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setStockProduct(null)}>Close</button></div></section></div>}
      {categoryFormOpen && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setCategoryFormOpen(false); }}><section className="product-modal category-modal" role="dialog" aria-modal="true" aria-labelledby="category-form-title"><div className="modal-heading"><div><p className="eyebrow">PRODUCT ORGANIZATION</p><h2 id="category-form-title">{editingCategoryId ? "Edit category" : "Add a category"}</h2></div><button className="modal-close" onClick={() => setCategoryFormOpen(false)} aria-label="Close">×</button></div><form className="product-form" onSubmit={saveCategory}><div className="form-columns"><label>Category name<input required maxLength={120} value={categoryName} onChange={(event) => setCategoryName(event.target.value)} placeholder="e.g. Productivity" /></label><label>Icon<input required maxLength={34} placeholder="Emoji or :Telegram emoji ID:" value={categoryEmoji} onChange={(event) => setCategoryEmoji(event.target.value)} /></label></div><div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setCategoryFormOpen(false)}>Cancel</button><button type="submit" className="primary-button compact" disabled={savingCategory}>{savingCategory ? "Saving…" : editingCategoryId ? "Save category" : "Create category"}</button></div></form></section></div>}
      <footer className="page-footer"><span>Nova Keys Operations</span><span>Deposits verified on BNB Smart Chain</span></footer>
    </main>
  </div>;
}
