from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from expenses.models import Budget, CustomCategory, Expense, MonthlyBudget, RecurringExpense

User = get_user_model()


class BudgetModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='testpass')
        self.category = CustomCategory.objects.create(user=self.user, name='Food', icon='🍔')
        self.month = timezone.now().date().replace(day=1)

    def test_budget_unique_together_constraint(self):
        Budget.objects.create(user=self.user, category=self.category, month=self.month, amount=Decimal('1000.00'))
        with self.assertRaises(IntegrityError):
            Budget.objects.create(user=self.user, category=self.category, month=self.month, amount=Decimal('2000.00'))


class AddAndEditExpenseTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='expensetest', password='secret123')
        self.other_user = User.objects.create_user(username='otheruser', password='secret123')
        self.client.login(username='expensetest', password='secret123')
        self.category = CustomCategory.objects.create(user=self.user, name='Transport', icon='🚕')
        self.add_url = reverse('add_expense')

    def test_add_expense_successful(self):
        today = timezone.localdate()
        data = {
            'amount': '150.75',
            'category': str(self.category.id),
            'date': today.strftime('%Y-%m-%d'),
            'description': 'Uber ride',
            'payment_type': Expense.CASH,
            'is_recurring': '',
        }
        response = self.client.post(self.add_url, data, follow=True)
        self.assertRedirects(response, reverse('dashboard'))
        expense = Expense.objects.filter(user=self.user, description='Uber ride').first()
        self.assertIsNotNone(expense)
        self.assertEqual(expense.amount, Decimal('150.75'))
        self.assertEqual(expense.category, self.category)
        self.assertEqual(expense.date, today)

    def test_add_expense_allows_31st_day_of_month(self):
        dec_31 = date(2026, 12, 31)
        with patch('expenses.views.timezone.localdate', return_value=dec_31):
            data = {
                'amount': '200.00',
                'category': str(self.category.id),
                'date': '2026-12-31',
                'description': 'Year end dinner',
                'payment_type': Expense.ONLINE,
            }
            response = self.client.post(self.add_url, data, follow=True)
            self.assertRedirects(response, reverse('dashboard'))
            self.assertTrue(Expense.objects.filter(user=self.user, date=dec_31).exists())

    def test_add_expense_rejects_invalid_and_negative_amounts_gracefully(self):
        today = timezone.localdate().strftime('%Y-%m-%d')
        for bad_amount in ('abc', '-50', '0', ''):
            response = self.client.post(self.add_url, {
                'amount': bad_amount,
                'category': str(self.category.id),
                'date': today,
                'description': 'Bad entry',
                'payment_type': Expense.CASH,
            })
            self.assertEqual(response.status_code, 200)
        self.assertEqual(Expense.objects.filter(user=self.user).count(), 0)

    def test_edit_expense_rejects_invalid_amount_and_blocks_other_user(self):
        today = timezone.localdate()
        expense = Expense.objects.create(
            user=self.user,
            category=self.category,
            amount=Decimal('100.00'),
            date=today,
            description='Bus ticket',
            payment_type=Expense.CASH,
        )
        edit_url = reverse('edit_expense', args=[expense.id])

        # Invalid amount returns 200 with validation error, does not mutate
        response = self.client.post(edit_url, {
            'amount': '-25',
            'category': str(self.category.id),
            'date': today.strftime('%Y-%m-%d'),
            'description': 'Updated bus',
            'payment_type': Expense.CASH,
        })
        self.assertEqual(response.status_code, 200)
        expense.refresh_from_db()
        self.assertEqual(expense.amount, Decimal('100.00'))

        # Other user cannot access or delete
        self.client.login(username='otheruser', password='secret123')
        self.assertEqual(self.client.get(edit_url).status_code, 404)
        self.assertEqual(self.client.get(reverse('delete_expense', args=[expense.id])).status_code, 404)


class CategoryAndBudgetTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='budgetuser', password='secret123')
        self.client.login(username='budgetuser', password='secret123')

    def test_manage_categories_prevents_empty_and_duplicate_categories(self):
        url = reverse('manage_categories')
        # Blank category rejected
        self.client.post(url, {'name': '   '})
        # Create valid category
        self.client.post(url, {'name': 'Fitness'})
        self.assertEqual(CustomCategory.objects.filter(user=self.user, name='Fitness').count(), 1)
        # Case-insensitive duplicate does not crash with IntegrityError
        response = self.client.post(url, {'name': 'fitness'}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(CustomCategory.objects.filter(user=self.user, name__iexact='fitness').count(), 1)

    def test_set_budget_monthly_and_category_validation(self):
        url = reverse('set_budget')
        month_str = timezone.localdate().strftime('%Y-%m')

        # Invalid monthly amount rejected gracefully
        response = self.client.post(url, {
            'action': 'set_monthly_budget',
            'monthly_month': month_str,
            'monthly_amount': 'not-a-number',
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(MonthlyBudget.objects.filter(user=self.user).count(), 0)

        # Valid monthly budget
        self.client.post(url, {
            'action': 'set_monthly_budget',
            'monthly_month': month_str,
            'monthly_amount': '15000',
        })
        self.assertEqual(MonthlyBudget.objects.filter(user=self.user).count(), 1)


class SearchReportExportAndRecurringTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='reportuser', password='secret123')
        self.client.login(username='reportuser', password='secret123')
        self.category = CustomCategory.objects.create(user=self.user, name='Groceries', icon='🛒')

    def test_report_computes_dynamic_avg_per_month(self):
        today = timezone.localdate()
        Expense.objects.create(
            user=self.user,
            category=self.category,
            amount=Decimal('600.00'),
            date=today,
            description='Weekly groceries',
            payment_type=Expense.ONLINE,
        )
        response = self.client.get(reverse('report'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['avg_per_month'], Decimal('600.00'))
        self.assertContains(response, '₹600')
        self.assertNotContains(response, '₹12,450')

    def test_search_and_export_csv(self):
        today = timezone.localdate()
        Expense.objects.create(
            user=self.user,
            category=self.category,
            amount=Decimal('450.00'),
            date=today,
            description='Milk and fruits',
            payment_type=Expense.CASH,
        )
        search_res = self.client.get(reverse('search'), {'q': 'Milk'})
        self.assertEqual(search_res.status_code, 200)
        self.assertContains(search_res, 'Milk and fruits')

        csv_res = self.client.get(reverse('export_csv'))
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn('text/csv', csv_res.headers['Content-Type'])
        self.assertIn('Milk and fruits', csv_res.content.decode('utf-8'))

    def test_recurring_expense_sync_and_stop(self):
        today = timezone.localdate()
        rule = RecurringExpense.objects.create(
            user=self.user,
            category=self.category,
            amount=Decimal('999.00'),
            note='Gym membership',
            payment_type=Expense.ONLINE,
            frequency=RecurringExpense.MONTHLY,
            start_date=today,
            next_run_date=today,
        )
        dash_res = self.client.get(reverse('dashboard'))
        self.assertEqual(dash_res.status_code, 200)
        self.assertTrue(Expense.objects.filter(user=self.user, source_recurring=rule).exists())

        stop_res = self.client.get(reverse('delete_recurring_expense', args=[rule.id]), follow=True)
        self.assertEqual(stop_res.status_code, 200)
        rule.refresh_from_db()
        self.assertFalse(rule.is_active)
        self.assertTrue(Expense.objects.filter(user=self.user, source_recurring=rule).exists())


class SEORoutesTests(TestCase):
    def setUp(self):
        self.client = Client()

    def test_public_pages_render(self):
        for name in ('home', 'features', 'faq', 'contact', 'about_me', 'terms', 'privacy', 'login', 'signup'):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200, f'{name} failed')

    def test_features_view_unauthenticated(self):
        response = self.client.get(reverse('features'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Take Control of Your Money")
        self.assertContains(response, "Instant Expense Entry")

    def test_faq_view_unauthenticated(self):
        response = self.client.get(reverse('faq'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Frequently Asked Questions")
        self.assertContains(response, "Is KharchaGraph completely free to use?")

    def test_contact_view_unauthenticated(self):
        response = self.client.get(reverse('contact'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Get In Touch")
        self.assertContains(response, "kharchagraph@gmail.com")

    def test_robots_txt(self):
        response = self.client.get(reverse('robots_txt'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers['Content-Type'].startswith('text/plain'))
        self.assertContains(response, "User-agent: *")
        self.assertContains(response, "Disallow: /admin/")
        self.assertContains(response, "Sitemap:")

    def test_sitemap_xml(self):
        response = self.client.get(reverse('sitemap_xml'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers['Content-Type'].startswith('application/xml'))
        self.assertContains(response, "<?xml version=")
        self.assertContains(response, "<urlset")
        self.assertContains(response, "<loc>")

    def test_google_verification_and_favicon(self):
        verify_res = self.client.get(reverse('google_verification'))
        self.assertEqual(verify_res.status_code, 200)
        self.assertContains(verify_res, 'google-site-verification: googleaf6e80428ae4c3fe.html')

        fav_res = self.client.get(reverse('favicon_ico'))
        self.assertEqual(fav_res.status_code, 200)
        self.assertEqual(fav_res.headers['Content-Type'], 'image/x-icon')
