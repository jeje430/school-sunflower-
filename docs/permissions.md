# صلاحيات المسارات

المسار غير المذكور مرفوض. الدخول المجهول يُعاد إلى صفحة الدخول إلا صفحة الدخول نفسها.

| المسار | الشاشة | الأدوار |
| --- | --- | --- |
| `accounts:login` | تسجيل الدخول | عام |
| `parents:login` | دخول ولي الأمر | عام |
| `academics:monthly_sheet` | التقييم الشهري | admin، exams_coordinator |
| `academics:report` | الصحف | admin |
| `academics:report_collections` | كشف المقبوضات والخزينة | admin، finance |
| `academics:report_coverage` | تغطية المعلمين | admin، exams_coordinator |
| `academics:report_staff` | كشف الكادر والمعلمين | admin |
| `academics:report_students` | تقرير الطلاب والقيد | admin، general_staff، registrar |
| `academics:report_withdrawals` | تقرير الانسحاب | admin، finance، registrar |
| `academics:reports_center` | التقارير | admin، finance، general_staff، registrar |
| `academics:delete_subject` | حذف مادة غير مستخدمة | admin (POST) |
| `academics:subject_list` | المواد وتنسيب المعلمين | admin |
| `academics:years` | السنوات والصفوف | admin |
| `accounts:activity_disable` | إيقاف من شاشة النشاط | admin |
| `accounts:activity_user` | نشاط موظف | admin |
| `accounts:attendance` | الحضور | admin، general_staff، registrar |
| `accounts:attendance_absences` | غياب اليوم | admin، general_staff، registrar |
| `accounts:attendance_reports` | تقارير الحضور | admin، general_staff، registrar |
| `accounts:attendance_settings` | إعدادات الحضور | admin |
| `accounts:end_session` | إنهاء الجلسة | admin |
| `accounts:guardian_reset` | إصدار رمز ولي الأمر | admin |
| `accounts:guardian_reveal` | عرض رمز ولي الأمر | admin |
| `accounts:guardian_toggle` | إيقاف أو تفعيل ولي الأمر | admin |
| `accounts:guardians` | أولياء الأمور | admin |
| `accounts:logout` | خروج | admin، exams_coordinator، finance، general_staff، registrar، teacher |
| `accounts:password_change` | تغيير الرمز | admin، exams_coordinator، finance، general_staff، registrar، teacher |
| `accounts:section` | المعلمون | admin، general_staff |
| `accounts:staff_toggle` | إيقاف أو تفعيل | admin |
| `accounts:user_reset` | إصدار رمز جديد | admin |
| `accounts:user_reveal` | عرض الرمز | admin |
| `accounts:user_unlock` | فك القفل | admin |
| `accounts:users` | المستخدمون | admin |
| `accounts:welcome` | اللوحة | admin، exams_coordinator، finance، general_staff، registrar، teacher |
| `finance:balances` | الأرصدة | admin، finance، general_staff |
| `finance:cheque_action` | حالة الصك | admin |
| `finance:expense_approve` | اعتماد مصروف | admin |
| `finance:expense_cancel` | إلغاء مصروف | admin |
| `finance:expense_categories` | تصنيفات المصروف | admin |
| `finance:expense_file` | مرفق مصروف | admin |
| `finance:expenses` | المصروفات وحساب المدرسة | admin |
| `finance:expenses_csv` | كشف المصروفات Excel | admin |
| `finance:expenses_pdf` | كشف المصروفات PDF | admin |
| `finance:family` | صفحة العائلة | admin، finance، general_staff |
| `finance:fee_items` | أسعار ورسوم الصفوف | admin |
| `finance:fee_settings` | هيكل الرسوم | admin |
| `finance:fee_types` | أنواع الرسوم | admin |
| `finance:fees` | الرسوم | admin، finance، general_staff |
| `finance:invoice` | فاتورة | admin، finance، general_staff |
| `finance:invoices` | الفواتير | admin، finance، general_staff |
| `finance:management` | الإدارة المالية | admin |
| `finance:optional` | بند اختياري | admin |
| `finance:payment_cancel` | إلغاء دفعة | admin |
| `finance:payment_create` | تسجيل دفعة | admin، finance، general_staff |
| `finance:payment_preview` | معاينة التوزيع | admin، finance، general_staff |
| `finance:payments` | الدفعات | admin، finance، general_staff |
| `finance:plans` | خطط الأقساط | admin |
| `finance:toggle_plan_status` | تفعيل أو تعطيل خطة أقساط | admin (POST) |
| `finance:receipt` | إيصال | admin، finance، general_staff |
| `finance:reminder_open` | فتح تذكير واتساب | admin، finance، general_staff |
| `finance:reminder_queue` | طابور التذكير | admin، finance، general_staff |
| `finance:reminder_template` | قالب التذكير | admin |
| `finance:reminders` | التذكير | admin، finance، general_staff |
| `finance:treasury` | الصندوق | admin، finance |
| `finance:treasury_adjustment` | تسوية صندوق | admin |
| `finance:treasury_close` | إقفال الصندوق | admin، finance |
| `finance:treasury_csv` | تقرير الصندوق | admin، finance |
| `finance:treasury_opening` | رصيد افتتاحي | admin |
| `finance:treasury_pdf` | PDF الصندوق | admin، finance |
| `finance:treasury_reopen` | إعادة فتح يوم | admin |
| `finance:treasury_transfer` | تحويل خزينة | admin، finance |
| `grades:grade_entry` | إدخال درجات الصحيفة | admin، exams_coordinator، registrar، teacher |
| `grades:grade_entry_subjects_json` | مواد الصف للقائمة | admin، exams_coordinator، registrar، teacher |
| `grading:grading_entry` | إدخال الدرجات | admin، teacher |
| `grading:grading_entry_choose` | اختيار عند التعارض | admin، teacher |
| `grading:grading_evaluation_entry` | إدخال التقويم | admin، exams_coordinator، teacher |
| `grading:grading_home` | درجات وصحائف الشهرية | admin، exams_coordinator، registrar، teacher |
| `grading:grading_mark_settings` | إعدادات الدرجات | admin |
| `grading:grading_my_classes` | صفوفي | admin، teacher |
| `grading:grading_my_section` | شعبة المعلم | admin، teacher |
| `grading:grading_my_student` | طالب الشعبة | admin، teacher |
| `grading:grading_review` | مراجعة الدرجات | admin، exams_coordinator |
| `grading:grading_review_approve` | اعتماد الدرجات | admin، exams_coordinator |
| `grading:grading_review_edit` | تعديل المدير للدرجات | admin |
| `grading:grading_review_evaluation` | مجموعة التقويم | admin، exams_coordinator |
| `grading:grading_review_evaluation_approve` | اعتماد التقويم | admin، exams_coordinator |
| `grading:grading_review_evaluation_return` | إرجاع التقويم | admin، exams_coordinator |
| `grading:grading_review_evaluation_unlock` | فك اعتماد التقويم | admin، exams_coordinator |
| `grading:grading_review_marks` | مجموعة درجات | admin، exams_coordinator |
| `grading:grading_review_return` | إرجاع الدرجات | admin، exams_coordinator |
| `grading:grading_review_unlock` | فك اعتماد الدرجات | admin، exams_coordinator |
| `grading:grading_sheet_batch` | طباعة شعبة | admin، registrar |
| `grading:grading_sheet_blank` | نموذج فارغ | admin، registrar |
| `grading:grading_sheet_notify` | إبلاغ الصحيفة | admin، registrar |
| `grading:grading_sheet_pdf` | PDF الصحيفة | admin، registrar |
| `grading:grading_sheet_pending` | لم يطّلعوا | admin، registrar |
| `grading:grading_sheet_publish` | نشر الصحيفة | admin، registrar |
| `grading:grading_sheet_reissue` | إعادة إصدار صحيفة | admin، exams_coordinator |
| `grading:grading_sheet_reissue_section` | إعادة إصدار شعبة | admin، exams_coordinator |
| `grading:grading_sheet_student` | صحيفة طالب | admin، exams_coordinator، registrar |
| `grading:grading_sheet_template` | قالب الصحيفة | admin |
| `grading:grading_sheets` | الصحيفة الشهرية | admin، exams_coordinator، registrar |
| `parents:attendance` | حضور الأبناء | guardian |
| `parents:attendance_student` | حضور ابن | guardian |
| `parents:fees` | رسوم العائلة | guardian |
| `parents:former` | أبناء سابقون | guardian |
| `parents:home` | بوابة ولي الأمر | guardian |
| `parents:logout` | خروج ولي الأمر | guardian |
| `parents:password_change` | تغيير رمز ولي الأمر | guardian |
| `parents:receipt` | إيصال ولي الأمر | guardian |
| `parents:refund_voucher` | سند صرف ولي الأمر | guardian |
| `parents:report` | كشف نصي سابق | guardian |
| `parents:reports` | كشوف نصية سابقة | guardian |
| `parents:sheet` | صحيفة الابن | guardian |
| `parents:sheet_ack` | تم الاطلاع | guardian |
| `parents:sheet_pdf` | PDF الصحيفة | guardian |
| `parents:sheet_png` | صورة الصحيفة | guardian |
| `parents:sheets` | الصحيفة الشهرية | guardian |
| `settings:home` | الإعدادات العامة | admin |
| `students:archive` | أرشفة | admin |
| `students:create` | إضافة طالب | admin، general_staff، registrar |
| `students:delete` | حذف طالب | admin |
| `students:detail` | طالب | admin، general_staff، registrar |
| `students:leave` | تسجيل انسحاب أو نقل | admin، registrar |
| `students:leave_letter` | ورقة نقل | admin، registrar |
| `students:list` | الطلاب | admin، general_staff، registrar |
| `students:photo` | صورة الطالب | admin، general_staff، registrar |
| `students:re_enroll` | إعادة قيد | admin، registrar |
| `students:restore` | استعادة | admin |
| `students:sibling_prices` | أسعار الإخوة | admin، general_staff، registrar |
| `students:update` | تعديل طالب | admin، general_staff، registrar |
| `students:year_rollover` | إغلاق السنة | admin، registrar |
| `students:year_rollover_confirm` | تأكيد الإغلاق | admin |
| `students:year_rollover_copy` | نسخ إعدادات السنة | admin |
| `students:year_rollover_correct` | تصحيح قيد | admin |
| `students:year_rollover_invoices` | فواتير السنة الجديدة | admin |
| `students:year_rollover_open` | فتح سنة جديدة | admin |
| `students:year_rollover_preview` | معاينة الإغلاق | admin، registrar |
| `students:year_rollover_promote` | قرارات الترفيع | admin، registrar |
| `students:year_rollover_run` | تأكيد الترفيع وبدء السنة | admin |
| `students:year_rollover_sequence` | ترتيب الصفوف | admin |
| `students:year_rollover_undo` | تراجع الإغلاق | admin |
| `withdrawals:withdrawal_adjust` | تعديل التسوية | admin، finance |
| `withdrawals:withdrawal_approve` | اعتماد الانسحاب | admin |
| `withdrawals:withdrawal_cancel` | إلغاء الانسحاب | admin |
| `withdrawals:withdrawal_case` | ملف انسحاب | admin، finance، registrar |
| `withdrawals:withdrawal_complete` | إتمام الانسحاب | admin |
| `withdrawals:withdrawal_create` | ملف انسحاب | admin، registrar |
| `withdrawals:withdrawal_credit` | رصيد العائلة الدائن | admin |
| `withdrawals:withdrawal_list` | الانسحاب والنقل | admin، finance، registrar |
| `withdrawals:withdrawal_policy` | سياسة الانسحاب | admin |
| `withdrawals:withdrawal_ready` | تجهيز التسوية | admin، finance |
| `withdrawals:withdrawal_refund` | طلب سند صرف | admin، finance |
| `withdrawals:withdrawal_refund_approve` | اعتماد سند الصرف | admin |
| `withdrawals:withdrawal_refund_cancel` | إلغاء سند الصرف | admin |
| `withdrawals:withdrawal_reinstate` | إعادة القيد | admin |
| `withdrawals:withdrawal_save` | حفظ مسودة الانسحاب | admin، registrar |
| `withdrawals:withdrawal_voucher` | سند الصرف | admin، finance |
| `admin:` | لوحة Django | admin |
