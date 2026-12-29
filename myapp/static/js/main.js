function renderFooter() {
	const mount = document.querySelector('[data-footer]');
	if (!mount) return;
	const urls = window.FRESHBITE_URLS;
	mount.innerHTML = `
		<footer class="footer"><div class="container"><div class="footer__grid">
			<div><h2>Fresh<span>Bite</span></h2><p>Browse restaurant listings and menus from the local directory.</p></div>
			<div><h3>Explore</h3><p><a href="${urls.home}">Home</a></p><p><a href="${urls.restaurants}">Restaurants</a></p><p><a href="${urls.menu}">Menu</a></p></div>
			<div><h3>Information</h3><p><a href="${urls.about}">About us</a></p><p><a href="${urls.contact}">Contact</a></p></div>
		</div><div class="footer__bottom"><p>&copy; ${new Date().getFullYear()} FreshBite.</p></div></div></footer>`;
}

document.addEventListener('DOMContentLoaded', () => {
	const menu = document.querySelector('[data-menu]');
	const toggle = document.querySelector('[data-menu-toggle]');
	if (menu && toggle) {
		toggle.addEventListener('click', () => {
			const open = menu.classList.toggle('is-open');
			toggle.setAttribute('aria-expanded', String(open));
			toggle.querySelector('.sr-only').textContent = open ? 'Close navigation menu' : 'Open navigation menu';
		});
		menu.querySelectorAll('.navbar__link').forEach((link) => link.addEventListener('click', () => {
			menu.classList.remove('is-open');
			toggle.setAttribute('aria-expanded', 'false');
			toggle.querySelector('.sr-only').textContent = 'Open navigation menu';
		}));
	}
	renderFooter();
});
