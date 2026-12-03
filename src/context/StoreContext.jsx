import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { PRODUCTS } from '../data/products'
import { COUPONS, FREE_SHIPPING_FROM, SHIPPING_FEE, load, save } from '../lib/utils'
import { api, apiEnabled } from '../lib/api'

const StoreContext = createContext(null)
export const useStore = () => useContext(StoreContext)

// With a backend (VITE_API_URL set) products, accounts, orders, coupons and the
// wishlist come from the Flask + MySQL API. Without one, the store works as a
// demo and keeps everything in this browser (localStorage).
export function StoreProvider({ children }) {
  const [products, setProducts] = useState(PRODUCTS)
  const [cart, setCart] = useState(() => load('voltix-cart', []))
  const [wishlist, setWishlist] = useState(() => load('voltix-wishlist', []))
  const [orders, setOrders] = useState(() => load('voltix-orders', []))
  const [user, setUser] = useState(() => load('voltix-user', null))
  const [coupon, setCoupon] = useState(null)
  const [cartOpen, setCartOpen] = useState(false)
  const [toasts, setToasts] = useState([])

  useEffect(() => save('voltix-cart', cart), [cart])
  useEffect(() => save('voltix-wishlist', wishlist), [wishlist])
  useEffect(() => save('voltix-orders', orders), [orders])
  useEffect(() => save('voltix-user', user), [user])

  const toast = useCallback((message, type = 'success') => {
    const id = Math.random().toString(36).slice(2)
    setToasts((t) => [...t, { id, message, type }])
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 2800)
  }, [])

  const token = user?.token

  // Live prices and stock from the database (the built-in list is the fallback).
  useEffect(() => {
    if (!apiEnabled) return
    api('/products').then((d) => d.products?.length && setProducts(d.products)).catch(() => {})
  }, [])

  // Signed in: load this account's orders and wishlist from the server.
  useEffect(() => {
    if (!apiEnabled || !token) return
    api('/orders', { token }).then((d) => setOrders(d.orders)).catch((e) => e.status === 401 && setUser(null))
    api('/wishlist', { token })
      .then(async (d) => {
        // Items saved before logging in are added to the account.
        const local = load('voltix-wishlist', []).filter((id) => !d.ids.includes(id))
        let ids = d.ids
        for (const id of local) ids = (await api(`/wishlist/${id}`, { method: 'PUT', token })).ids
        setWishlist(ids)
      })
      .catch(() => {})
  }, [token])

  const findProduct = useCallback((slug) => products.find((p) => p.slug === slug), [products])

  const addToCart = useCallback((product, qty = 1, color = product.colors[0], { open = true } = {}) => {
    setCart((c) => {
      const key = `${product.id}-${color}`
      const found = c.find((i) => i.key === key)
      if (found) return c.map((i) => (i.key === key ? { ...i, qty: Math.min(10, i.qty + qty) } : i))
      return [...c, { key, id: product.id, qty, color }]
    })
    toast(`${product.name} added to cart`)
    if (open) setCartOpen(true)
  }, [toast])

  const updateQty = (key, qty) => setCart((c) => c.map((i) => (i.key === key ? { ...i, qty: Math.max(1, Math.min(10, qty)) } : i)))
  const removeFromCart = (key) => setCart((c) => c.filter((i) => i.key !== key))
  const clearCart = () => setCart([])

  const toggleWishlist = (product) => {
    const has = wishlist.includes(product.id)
    toast(has ? 'Removed from wishlist' : `${product.name} saved to wishlist`, has ? 'info' : 'success')
    setWishlist((w) => (has ? w.filter((id) => id !== product.id) : [...w, product.id]))
    if (apiEnabled && token) {
      api(`/wishlist/${product.id}`, { method: has ? 'DELETE' : 'PUT', token }).then((d) => setWishlist(d.ids)).catch(() => {})
    }
  }
  const inWishlist = (id) => wishlist.includes(id)

  const applyCoupon = async (code) => {
    const c = code.trim().toUpperCase()
    if (!c) return false
    let rate = COUPONS[c]
    if (apiEnabled) {
      try {
        rate = (await api('/coupons/validate', { method: 'POST', body: { code: c } })).rate
      } catch (e) {
        toast(e.message, 'error')
        return false
      }
    }
    if (!rate) {
      toast('That coupon code is not valid', 'error')
      return false
    }
    setCoupon({ code: c, rate })
    toast(`Coupon ${c} applied – ${rate * 100}% off`)
    return true
  }

  const items = useMemo(
    () => cart.map((i) => ({ ...i, product: products.find((p) => p.id === i.id) })).filter((i) => i.product),
    [cart, products]
  )
  const totals = useMemo(() => {
    const subtotal = items.reduce((s, i) => s + i.product.price * i.qty, 0)
    const discountAmt = coupon ? Math.round(subtotal * coupon.rate * 100) / 100 : 0
    const shipping = subtotal === 0 || subtotal - discountAmt >= FREE_SHIPPING_FROM ? 0 : SHIPPING_FEE
    const tax = Math.round((subtotal - discountAmt) * 0.05 * 100) / 100
    return { subtotal, discount: discountAmt, shipping, tax, total: Math.round((subtotal - discountAmt + shipping + tax) * 100) / 100, count: items.reduce((s, i) => s + i.qty, 0) }
  }, [items, coupon])

  const finishOrder = (order) => {
    setOrders((o) => [order, ...o.filter((x) => x.id !== order.id)])
    setCart([])
    setCoupon(null)
    return order.id
  }

  // details: { customer, address, delivery, payment, grandTotal }
  const placeOrder = async (details) => {
    if (apiEnabled) {
      // The server works out prices, totals and stock itself; card numbers are never sent.
      const { order } = await api('/orders', {
        method: 'POST',
        token,
        body: {
          items: items.map(({ id, qty, color }) => ({ id, qty, color })),
          coupon: coupon?.code,
          customer: details.customer,
          address: details.address,
          delivery: details.delivery.id,
          payment: details.payment,
        },
      })
      api('/products').then((d) => d.products?.length && setProducts(d.products)).catch(() => {})
      return finishOrder(order)
    }
    const id = 'VX' + Date.now().toString().slice(-7)
    const order = { id, date: new Date().toISOString(), items: items.map(({ id, qty, color, product }) => ({ id, qty, color, name: product.name, price: product.price, photo: product.photos[0] })), totals, ...details, status: 'Processing' }
    return finishOrder(order)
  }

  // mode: 'login' | 'register'
  const signIn = async (mode, { name, email, password }) => {
    let u
    if (apiEnabled) {
      const d = await api(`/auth/${mode}`, { method: 'POST', body: mode === 'register' ? { name, email, password } : { email, password } })
      u = { ...d.user, token: d.token }
    } else {
      u = { name: mode === 'register' ? name.trim() : email.split('@')[0].replace(/^\w/, (c) => c.toUpperCase()), email }
    }
    setUser(u)
    toast(`Welcome, ${u.name.split(' ')[0]}!`)
    return u
  }

  const logout = () => {
    setUser(null)
    if (apiEnabled) {
      setOrders([])
      setWishlist([])
    }
    toast('You have been logged out', 'info')
  }

  const updateProfile = async ({ name, phone }) => {
    if (apiEnabled && token) {
      const d = await api('/auth/me', { method: 'PATCH', token, body: { name, phone } })
      setUser({ ...user, ...d.user })
    } else {
      setUser({ ...user, name, phone })
    }
    toast('Profile saved')
  }

  const value = {
    products, findProduct, apiEnabled,
    cart: items, totals, addToCart, updateQty, removeFromCart, clearCart,
    wishlist, toggleWishlist, inWishlist,
    coupon, applyCoupon, removeCoupon: () => setCoupon(null),
    orders, placeOrder,
    user, signIn, logout, updateProfile,
    cartOpen, setCartOpen, toasts, toast,
  }
  return <StoreContext.Provider value={value}>{children}</StoreContext.Provider>
}
