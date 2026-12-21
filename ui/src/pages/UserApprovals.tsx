// NOSONAR(typescript:S3776): UI components have intrinsic branching for UX states
import { motion } from "framer-motion";
import {
  Calendar,
  CheckCircle2,
  Mail,
  RefreshCw,
  Search,
  ShieldCheck,
  User,
  UserCheck,
  XCircle,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button, Card, EmptyState, Pagination } from "../components/ui";
import { useNotify } from "../context/NotificationContext";
import {
  type PendingUser,
  fetchPendingUsers,
  reviewUserRegistration,
} from "../lib/admin-fetch";

export default function UserApprovals() {
  const { t, i18n } = useTranslation();
  const { notify } = useNotify();
  const isRtl = i18n.language === "ar";

  const [users, setUsers] = useState<PendingUser[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const pageSize = 20;
  const [loading, setLoading] = useState(true);
  const [reviewingId, setReviewingId] = useState<string | null>(null);
  const [selectedRoles, setSelectedRoles] = useState<Record<string, "viewer" | "engineer">>({});
  const [reviewReasons, setReviewReasons] = useState<Record<string, string>>({});
  const [search, setSearch] = useState("");

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchPendingUsers(page, pageSize);
      setUsers(res.users || []);
      setTotal(res.total || 0);
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("userApprovals.loadError", "Failed to load pending users");
      notify("error", msg);
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, notify, t]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleRoleChange = (userId: string, role: "viewer" | "engineer") => {
    setSelectedRoles((prev) => ({ ...prev, [userId]: role }));
  };

  const handleReasonChange = (userId: string, reason: string) => {
    setReviewReasons((prev) => ({ ...prev, [userId]: reason }));
  };

  const handleReview = async (userId: string, action: "approve" | "reject") => {
    setReviewingId(userId);
    const role = selectedRoles[userId] || "viewer";
    const reason = reviewReasons[userId]?.trim() || undefined;

    try {
      await reviewUserRegistration(userId, { action, role, reason });
      notify(
        "success",
        action === "approve"
          ? t("userApprovals.approvedSuccess", {
              role,
              defaultValue: isRtl ? `تمت الموافقة على الحساب وتعيين الدور: ${role}` : `User approved as ${role}`,
            })
          : t("userApprovals.rejectedSuccess", {
              defaultValue: isRtl ? "تم رفض طلب التسجيل بنجاح" : "User registration rejected",
            })
      );
      // Remove reviewed user immediately and refresh total
      setUsers((prev) => prev.filter((u) => u.id !== userId));
      setTotal((prev) => Math.max(0, prev - 1));
      // Re-fetch to ensure pagination sync
      if (users.length <= 1 && page > 1) {
        setPage((p) => p - 1);
      } else {
        void loadData();
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("userApprovals.reviewError", "Review action failed");
      notify("error", msg);
    } finally {
      setReviewingId(null);
    }
  };

  const filteredUsers = useMemo(() => {
    if (!search.trim()) return users;
    const q = search.toLowerCase();
    return users.filter(
      (u) =>
        u.username.toLowerCase().includes(q) ||
        u.email.toLowerCase().includes(q) ||
        (u.tenant_id && u.tenant_id.toLowerCase().includes(q))
    );
  }, [users, search]);

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6" dir={isRtl ? "rtl" : "ltr"}>
      {/* Header */}
      <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-amber-500/10 border border-amber-500/30 flex items-center justify-center text-amber-400">
              <UserCheck className="w-5 h-5" />
            </div>
            <div>
              <div className="flex items-center gap-2.5">
                <h1 className="text-xl font-bold text-[var(--text-primary)]">
                  {t("userApprovals.title", isRtl ? "موافقات المستخدمين" : "User Approvals")}
                </h1>
                <Badge variant={total > 0 ? "warning" : "default"}>
                  {total} {t("userApprovals.pendingBadge", isRtl ? "معلّق" : "Pending")}
                </Badge>
              </div>
              <p className="text-xs text-[var(--text-secondary)] mt-0.5">
                {t(
                  "userApprovals.description",
                  isRtl
                    ? "مراجعة واعتماد طلبات التسجيل الجديدة وتحديد الصلاحيات الهندسية"
                    : "Review and approve new registration requests and assign role privileges"
                )}
              </p>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-3 self-end sm:self-auto">
          <Button
            variant="outline"
            size="sm"
            onClick={loadData}
            disabled={loading}
            icon={RefreshCw}
          >
            {t("userApprovals.refresh", isRtl ? "تحديث" : "Refresh")}
          </Button>
        </div>
      </div>

      {/* Filter / Search Bar */}
      <div className="flex items-center gap-3">
        <div className="relative flex-1 max-w-md">
          <Search className="w-4 h-4 absolute top-1/2 -translate-y-1/2 left-3 rtl:left-auto rtl:right-3 text-[var(--text-muted)]" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={t("userApprovals.searchPlaceholder", isRtl ? "بحث بالاسم أو البريد..." : "Search by name or email...")}
            className="w-full bg-[var(--bg-card)] border border-[var(--border-primary)] rounded-xl py-2 pl-9 pr-3 rtl:pl-3 rtl:pr-9 text-xs text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:border-[var(--accent-primary)]"
          />
        </div>
      </div>

      {/* Content */}
      {loading && users.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-16 gap-3">
          <div className="w-8 h-8 border-2 border-[var(--accent-primary)] border-t-transparent rounded-full animate-spin" />
          <p className="text-xs text-[var(--text-muted)]">
            {t("userApprovals.loading", isRtl ? "جاري تحميل الطلبات..." : "Loading pending requests...")}
          </p>
        </div>
      ) : filteredUsers.length === 0 ? (
        <Card className="p-12 text-center">
          <EmptyState
            icon={<ShieldCheck className="w-12 h-12 text-emerald-400 mx-auto" />}
            title={t("userApprovals.emptyTitle", isRtl ? "لا توجد طلبات معلقة حالياً" : "No Pending Approvals")}
            description={t(
              "userApprovals.emptyDescription",
              isRtl
                ? "تمت مراجعة جميع طلبات التسجيل بنجاح. ستظهر هنا الطلبات الجديدة عند تقديمها."
                : "All registration requests have been reviewed. New requests will appear here."
            )}
          />
        </Card>
      ) : (
        <div className="space-y-4">
          {filteredUsers.map((u) => {
            const isProcessing = reviewingId === u.id;
            const currentRole = selectedRoles[u.id] || "viewer";
            const formattedDate = u.created_at
              ? new Date(u.created_at).toLocaleString(isRtl ? "ar-EG" : "en-US", {
                  dateStyle: "medium",
                  timeStyle: "short",
                })
              : "—";

            return (
              <motion.div
                key={u.id}
                layout
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, scale: 0.95 }}
                className="bg-[var(--bg-card)] border border-[var(--border-primary)] rounded-xl p-5 shadow-sm hover:border-[var(--border-hover)] transition-all"
              >
                <div className="flex flex-col lg:flex-row items-start lg:items-center justify-between gap-5">
                  {/* User Meta */}
                  <div className="flex items-start gap-4">
                    <div className="w-11 h-11 rounded-xl bg-blue-500/10 border border-blue-500/20 flex items-center justify-center text-blue-400 shrink-0 mt-0.5">
                      <User className="w-5 h-5" />
                    </div>
                    <div>
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="text-sm font-semibold text-[var(--text-primary)]">
                          {u.username}
                        </span>
                        <Badge variant="warning">
                          {t("userApprovals.pendingReviewBadge", isRtl ? "قيد المراجعة" : "Pending Review")}
                        </Badge>
                        {u.tenant_id && (
                          <span className="text-[10px] px-2 py-0.5 rounded bg-gray-500/10 text-[var(--text-muted)] border border-gray-500/20">
                            {t("userApprovals.tenant", "Tenant")}: {u.tenant_id}
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-4 mt-1 text-xs text-[var(--text-secondary)] flex-wrap">
                        <span className="flex items-center gap-1">
                          <Mail className="w-3.5 h-3.5 text-[var(--text-muted)]" />
                          {u.email}
                        </span>
                        <span className="flex items-center gap-1">
                          <Calendar className="w-3.5 h-3.5 text-[var(--text-muted)]" />
                          {formattedDate}
                        </span>
                      </div>
                    </div>
                  </div>

                  {/* Actions / Inputs */}
                  <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-3 w-full lg:w-auto">
                    {/* Role Selector */}
                    <div className="flex items-center gap-2">
                      <label
                        htmlFor={`role-select-${u.id}`}
                        className="text-xs text-[var(--text-secondary)] font-medium whitespace-nowrap"
                      >
                        {t("userApprovals.role", isRtl ? "الدور:" : "Role:")}
                      </label>
                      <select
                        id={`role-select-${u.id}`}
                        value={currentRole}
                        onChange={(e) =>
                          handleRoleChange(u.id, e.target.value as "viewer" | "engineer")
                        }
                        disabled={isProcessing}
                        className="bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded-lg px-2.5 py-1.5 text-xs text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
                      >
                        <option value="viewer">
                          {t("userApprovals.roleViewer", isRtl ? "مستعرض (Viewer)" : "Viewer (Read-only)")}
                        </option>
                        <option value="engineer">
                          {t("userApprovals.roleEngineer", isRtl ? "مهندس (Engineer)" : "Engineer (Studies & Edits)")}
                        </option>
                      </select>
                    </div>

                    {/* Optional Reason Input */}
                    <input
                      type="text"
                      placeholder={t("userApprovals.reasonPlaceholder", isRtl ? "ملاحظة / سبب (اختياري)..." : "Note / reason (optional)...")}
                      value={reviewReasons[u.id] || ""}
                      onChange={(e) => handleReasonChange(u.id, e.target.value)}
                      disabled={isProcessing}
                      className="bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded-lg px-2.5 py-1.5 text-xs text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:border-[var(--accent-primary)] w-full sm:w-48"
                    />

                    {/* Approve Button */}
                    <Button
                      variant="success"
                      size="sm"
                      onClick={() => handleReview(u.id, "approve")}
                      disabled={isProcessing}
                      icon={CheckCircle2}
                    >
                      {isProcessing
                        ? t("userApprovals.approving", isRtl ? "جاري الاعتماد..." : "Approving...")
                        : t("userApprovals.approve", isRtl ? "موافقة" : "Approve")}
                    </Button>

                    {/* Reject Button */}
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={() => handleReview(u.id, "reject")}
                      disabled={isProcessing}
                      icon={XCircle}
                    >
                      {isProcessing
                        ? t("userApprovals.rejecting", isRtl ? "جاري الرفض..." : "Rejecting...")
                        : t("userApprovals.reject", isRtl ? "رفض" : "Reject")}
                    </Button>
                  </div>
                </div>
              </motion.div>
            );
          })}

          {/* Pagination */}
          {total > pageSize && (
            <div className="flex justify-center pt-4">
              <Pagination
                page={page}
                totalPages={Math.ceil(total / pageSize)}
                onPageChange={setPage}
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
